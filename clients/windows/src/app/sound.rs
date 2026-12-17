//! The microphone's and the speaker's threads, OS-neutral: what goes to the
//! brain, what plays and when, when a device counts as lost, and which
//! device opens. `win::ui::audio` gives them WASAPI streams ([`Input`],
//! [`Output`]); the tests give them fakes.
//!
//! - The microphone tells the worker once ([`Command::MicLost`]) when its
//!   stream fails or goes quiet after it opened, never for a `close`, and
//!   the next `open` starts a new stream.
//! - The speaker keeps its stream full, so a late wake-up never runs it dry,
//!   and still goes silent at once: a pause stops the stream (what it holds
//!   stays for later), a flush also drops what it holds. Samples stay queued
//!   until the stream has played them, so nothing is lost or played twice.
//! - The speaker's stream closes a few seconds after the last sound: a
//!   running stream keeps Windows from sleeping.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use super::model::{Command, loudness};
use super::worker::{Mic, Speaker};

/// 24 kHz mono PCM16: the protocol's audio.
pub const RATE: u32 = 24_000;
/// 40 ms chunks, as the macOS app sends.
pub const CHUNK_BYTES: usize = (RATE as usize / 25) * 2;
/// How often the threads look at their stream while sound flows.
const TICK: Duration = Duration::from_millis(10);
/// A shared-mode capture stream delivers packets even in silence: none at
/// all for this long (in looks of [`TICK`], 3 to 5 s) and it is gone.
pub const STALL: Duration = Duration::from_secs(3);
/// The speaker's stream closes this long after its last sound.
const IDLE: Duration = Duration::from_secs(5);
/// Paused with a voice waiting: only a call wakes the thread.
const HELD: Duration = Duration::from_secs(1);
/// The longest a close or the app's exit waits for an audio thread: one
/// stuck in a device call (a stuck audio service) ends by itself later.
const LET_GO: Duration = Duration::from_millis(200);

/// Levels for the orb, 0..1, and whether the agent's voice is playing.
#[derive(Default)]
pub struct Levels {
    mic: AtomicU32,
    out: AtomicU32,
    playing: AtomicBool,
}

impl Levels {
    pub fn mic(&self) -> f32 {
        f32::from_bits(self.mic.load(Ordering::Relaxed))
    }
    pub fn out(&self) -> f32 {
        f32::from_bits(self.out.load(Ordering::Relaxed))
    }
    /// Some of the voice is still to be heard and it is not paused.
    pub fn playing(&self) -> bool {
        self.playing.load(Ordering::Relaxed)
    }
    fn set_mic(&self, v: f32) {
        self.mic.store(v.to_bits(), Ordering::Relaxed);
    }
    fn set_out(&self, v: f32) {
        self.out.store(v.to_bits(), Ordering::Relaxed);
    }
}

/// The chosen device (`id`) when it opens, else the Windows default. The
/// choice itself stays: the next open tries it first again.
pub fn open_either<D>(
    id: Option<&str>,
    open: impl Fn(Option<&str>) -> Result<D, String>,
    log: fn(&str),
    what: &str,
) -> Result<D, String> {
    if let Some(id) = id {
        match open(Some(id)) {
            Ok(d) => return Ok(d),
            Err(e) => log(&format!(
                "{what}: the chosen device did not open ({e}), the Windows default instead"
            )),
        }
    }
    open(None)
}

/// `f` for every item, each on a thread of its own, all at the same time.
/// In the items' order; None where a thread did not start or panicked.
pub fn each_at_once<T: Sync, R: Send>(items: &[T], f: impl Fn(&T) -> R + Sync) -> Vec<Option<R>> {
    let f = &f;
    std::thread::scope(|s| {
        let started: Vec<_> = items
            .iter()
            .map(|i| std::thread::Builder::new().spawn_scoped(s, move || f(i)))
            .collect();
        started
            .into_iter()
            .map(|t| t.ok().and_then(|t| t.join().ok()))
            .collect()
    })
}

/// A thread that can be waited for a limited time.
struct Joinable {
    thread: JoinHandle<()>,
    /// Disconnected when the thread has ended.
    done: Receiver<()>,
}

fn joinable(name: &str, f: impl FnOnce() + Send + 'static) -> std::io::Result<Joinable> {
    let (ended, done) = channel::<()>();
    let thread = std::thread::Builder::new().name(name.into()).spawn(move || {
        let _ended = ended;
        f();
    })?;
    Ok(Joinable { thread, done })
}

impl Joinable {
    fn is_finished(&self) -> bool {
        self.thread.is_finished()
    }

    /// Wait until `by` at most; a thread still busy then is left to end by itself.
    fn join_by(self, by: Instant) -> bool {
        match self.done.recv_timeout(by.saturating_duration_since(Instant::now())) {
            Err(RecvTimeoutError::Disconnected) => self.thread.join().is_ok(),
            _ => false,
        }
    }
}

// ------------------------------------------------------------- microphone

/// What a capture stream had ready.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Packet {
    None,
    Sound,
    Silent,
}

/// An open, started capture stream: PCM16 24 kHz mono.
pub trait Input {
    /// Append the next packet to `buf` (silence as zeros), if one is ready.
    /// An error is a reason a user can read: the stream is gone.
    fn read(&mut self, buf: &mut Vec<u8>) -> Result<Packet, String>;
}

/// Opens the stream of a device (None: the Windows default), on the thread
/// that reads it.
pub type OpenInput = Arc<dyn Fn(Option<&str>) -> Result<Box<dyn Input>, String> + Send + Sync>;

/// The microphone: a thread reading the stream while Live is on.
pub struct Microphone {
    tx: Sender<Command>,
    levels: Arc<Levels>,
    open: OpenInput,
    /// The chosen endpoint; None: the Windows default.
    device: Option<String>,
    run: Option<(Arc<AtomicBool>, Joinable)>,
    log: fn(&str),
    stall: Duration,
}

impl Microphone {
    pub fn new(tx: Sender<Command>, levels: Arc<Levels>, open: OpenInput, log: fn(&str)) -> Microphone {
        Microphone {
            tx,
            levels,
            open,
            device: None,
            run: None,
            log,
            stall: STALL,
        }
    }

    /// A thread is reading the stream. A lost stream turns `on` off before
    /// [`Command::MicLost`] goes out, so an `open` after it starts anew.
    pub fn is_open(&self) -> bool {
        self.run
            .as_ref()
            .is_some_and(|(on, t)| on.load(Ordering::SeqCst) && !t.is_finished())
    }
}

impl Mic for Microphone {
    fn open(&mut self) -> Result<(), String> {
        if self.is_open() {
            return Ok(());
        }
        // A thread that ended by itself (its stream was lost) is replaced.
        self.close();
        let on = Arc::new(AtomicBool::new(true));
        let (ready_tx, ready_rx) = channel::<Result<(), String>>();
        let (tx, levels, flag, open) = (self.tx.clone(), self.levels.clone(), on.clone(), self.open.clone());
        let (device, log, stall) = (self.device.clone(), self.log, self.stall);
        let thread = joinable("freefall-mic", move || {
            let mut dev = match open_either(device.as_deref(), |id| open(id), log, "mic") {
                Ok(d) => {
                    log("mic: open");
                    let _ = ready_tx.send(Ok(()));
                    d
                }
                Err(e) => {
                    log(&format!("mic: did not open: {e}"));
                    let _ = ready_tx.send(Err(e));
                    return;
                }
            };
            let lost = listen(dev.as_mut(), &flag, &tx, &levels, stall, log);
            drop(dev);
            levels.set_mic(0.0);
            log("mic: closed");
            // Once, and never for `close`: whichever turns `on` off first decides.
            if let Some(reason) = lost
                && flag.swap(false, Ordering::SeqCst)
            {
                log(&format!("mic: lost: {reason}"));
                let _ = tx.send(Command::MicLost(reason));
            }
        })
        .map_err(|e| format!("microphone thread: {e}"))?;
        match ready_rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok(())) => {
                self.run = Some((on, thread));
                Ok(())
            }
            Ok(Err(e)) => {
                thread.join_by(Instant::now() + LET_GO);
                Err(e)
            }
            Err(_) => {
                on.store(false, Ordering::SeqCst);
                Err("the microphone did not start".into())
            }
        }
    }

    /// The thread is waited for a while at most: off, it never reports a loss.
    fn close(&mut self) {
        if let Some((on, thread)) = self.run.take() {
            on.store(false, Ordering::SeqCst);
            thread.join_by(Instant::now() + LET_GO);
        }
    }

    fn set_device(&mut self, id: Option<String>) -> Result<(), String> {
        (self.log)(&format!(
            "mic: device {}",
            if id.is_some() { "chosen" } else { "default" }
        ));
        self.device = id;
        if self.is_open() {
            self.close();
            return self.open();
        }
        Ok(())
    }
}

impl Drop for Microphone {
    fn drop(&mut self) {
        self.close();
    }
}

/// Read 40 ms chunks to the worker until `on` goes off (None) or the stream
/// is lost (why).
fn listen(
    dev: &mut dyn Input,
    on: &AtomicBool,
    tx: &Sender<Command>,
    levels: &Levels,
    stall: Duration,
    log: fn(&str),
) -> Option<String> {
    let mut buf: Vec<u8> = Vec::with_capacity(CHUNK_BYTES * 4);
    // Looks in a row with no packet at all. Counted, not timed: the clock
    // jumps over a sleep of the PC, the looks do not.
    let (mut empty, most) = (0u128, stall.as_millis() / TICK.as_millis());
    // Every 5 s: chunks sent and how loud (the log's only audio facts).
    let (mut n, mut sum, mut peak, mut silent) = (0u32, 0f32, 0f32, 0u32);
    let mut since = Instant::now();
    while on.load(Ordering::SeqCst) {
        std::thread::sleep(TICK);
        empty += 1;
        loop {
            match dev.read(&mut buf) {
                Ok(Packet::None) => break,
                Ok(p) => {
                    empty = 0;
                    silent += u32::from(p == Packet::Silent);
                }
                Err(e) => return Some(e),
            }
        }
        if empty >= most {
            return Some("the microphone stopped sending sound".into());
        }
        while buf.len() >= CHUNK_BYTES {
            let chunk: Vec<u8> = buf.drain(..CHUNK_BYTES).collect();
            let l = loudness(chunk.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]])));
            levels.set_mic(l);
            n += 1;
            sum += l;
            peak = peak.max(l);
            if since.elapsed() >= Duration::from_secs(5) {
                log(&format!(
                    "mic: {n} chunks, level mean {:.2} peak {:.2}, {silent} silent packets",
                    sum / n.max(1) as f32,
                    peak
                ));
                (n, sum, peak, silent) = (0, 0.0, 0.0, 0);
                since = Instant::now();
            }
            if tx.send(Command::Audio(chunk)).is_err() {
                // The worker is gone: there is nobody to tell.
                return None;
            }
        }
    }
    None
}

// ---------------------------------------------------------------- speaker

/// An open render stream, stopped until `start`: PCM16 24 kHz mono.
pub trait Output {
    /// Samples the stream can hold.
    fn capacity(&self) -> usize;
    /// Samples it holds that the device has not played yet.
    fn padding(&mut self) -> Result<usize, String>;
    /// Append to what it holds, at most `capacity - padding`.
    fn write(&mut self, samples: &[i16]) -> Result<(), String>;
    fn start(&mut self) -> Result<(), String>;
    /// Stop playing; what it holds stays and plays after `start`.
    fn stop(&mut self) -> Result<(), String>;
    /// Drop what it holds (stopped only).
    fn reset(&mut self) -> Result<(), String>;
}

/// Opens the stream of a device (None: the Windows default), on the thread
/// that plays it.
pub type OpenOutput = Arc<dyn Fn(Option<&str>) -> Result<Box<dyn Output>, String> + Send + Sync>;

/// The voice between `play` and the stream. Only the speaker thread calls
/// the stream, and never with this locked: `play`, `pause`, `flush` and
/// `set_device` never wait for a device that is slow to answer.
#[derive(Default)]
struct Queue {
    /// Still to be heard, in order; the first `held` are in the stream.
    samples: VecDeque<i16>,
    held: usize,
    paused: bool,
    /// Flushes so far. One the stream has not caught up with means it
    /// holds voice that went: all of it is dropped, none of it is heard.
    flushes: u64,
    /// Where to play (None: the Windows default), and how often that changed.
    device: Option<String>,
    switches: u64,
    /// The speaker goes: the thread ends.
    quit: bool,
    /// A thread has a stream or is opening one. Set and cleared only under
    /// the lock, so a `play` either reaches the thread or starts a new one.
    thread: bool,
    /// Bumped by every call: one during a device call means look again at once.
    version: u64,
}

impl Queue {
    fn playing(&self) -> bool {
        !self.paused && !self.samples.is_empty()
    }

    fn flush(&mut self) {
        self.samples.clear();
        self.held = 0;
        self.flushes += 1;
    }

    /// The stream still holds `padding` of the `held` samples: the others
    /// have been heard. How loud they were, if there were any.
    fn heard(&mut self, padding: usize) -> Option<f32> {
        let n = self.held.saturating_sub(padding);
        self.held -= n;
        (n > 0).then(|| loudness(self.samples.drain(..n)))
    }
}

struct Shared {
    queue: Mutex<Queue>,
    wake: Condvar,
    levels: Arc<Levels>,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, Queue> {
        self.queue.lock().unwrap_or_else(|p| p.into_inner())
    }

    /// Under the lock, after every change: `playing` is never behind.
    fn show(&self, q: &Queue) {
        self.levels.playing.store(q.playing(), Ordering::Relaxed);
    }

    /// A call changed the queue: the thread looks again.
    fn changed(&self, q: &mut Queue) {
        q.version += 1;
        self.show(q);
        self.wake.notify_all();
    }
}

/// One look at the stream, taken under the lock.
struct Plan {
    version: u64,
    flushes: u64,
    paused: bool,
    /// Stop and let go of the stream (another device, or the speaker goes).
    leave: bool,
    /// What may follow what the stream holds.
    next: Vec<i16>,
}

/// What the look did to the stream, recorded under the lock.
struct Done {
    /// What the stream held before the write.
    padding: usize,
    written: usize,
}

fn plan(q: &Queue, capacity: usize, switches: u64) -> Plan {
    let leave = q.quit || q.switches != switches;
    let next = if leave || q.paused {
        Vec::new()
    } else {
        let end = q.samples.len().min(q.held + capacity);
        q.samples.range(q.held..end).copied().collect()
    };
    Plan {
        version: q.version,
        flushes: q.flushes,
        paused: q.paused,
        leave,
        next,
    }
}

/// The look's device calls, without the lock: drop what a flush dropped,
/// stop while paused (the stream keeps what it holds and goes on from that
/// sample), else fill all the room there is, so a late wake-up (a 10 ms
/// sleep can take 16 ms) never runs the stream dry. `seen`: the flushes the
/// stream has caught up with.
fn act(p: &Plan, out: &mut dyn Output, running: &mut bool, seen: &mut u64) -> Result<Done, String> {
    if p.flushes != *seen {
        // Reset works on a stopped stream only.
        if std::mem::take(running) {
            out.stop()?;
        }
        out.reset()?;
        *seen = p.flushes;
    }
    if p.leave || p.paused {
        if std::mem::take(running) {
            out.stop()?;
        }
        let padding = out.padding()?;
        return Ok(Done { padding, written: 0 });
    }
    let padding = out.padding()?;
    let written = out.capacity().saturating_sub(padding).min(p.next.len());
    if written > 0 {
        out.write(&p.next[..written])?;
    }
    if !*running && padding + written > 0 {
        out.start()?;
        *running = true;
    }
    Ok(Done { padding, written })
}

/// What the look did, under the lock again. After a flush that came during
/// the calls the stream holds only voice that went: nothing of it counts,
/// and the next look drops it.
fn record(q: &mut Queue, d: &Done, seen: u64) -> Option<f32> {
    if q.flushes != seen {
        return None;
    }
    let heard = q.heard(d.padding);
    q.held += d.written;
    heard
}

/// How a stream's run ended.
enum End {
    /// Nothing to play for `idle`: the thread ends.
    Idle,
    /// Another device, or the speaker goes; what was not heard stays queued.
    Leave,
    /// The stream failed: why, and whether any of the voice was heard on it.
    Failed(String, bool),
}

/// Play on `out`, opened for the device of `switches`.
fn run(shared: &Shared, out: &mut dyn Output, idle: Duration, switches: u64) -> End {
    let (levels, capacity) = (&shared.levels, out.capacity());
    let (mut running, mut heard_any, mut quiet) = (false, false, None::<Instant>);
    let mut q = shared.lock();
    // A new stream holds nothing, so there is nothing of it to drop.
    q.held = 0;
    let mut seen = q.flushes;
    loop {
        let p = plan(&q, capacity, switches);
        drop(q);
        let did = act(&p, out, &mut running, &mut seen);
        q = shared.lock();
        let d = match did {
            Ok(d) => d,
            Err(e) => {
                // Gone with the stream: what it held is played again on the next.
                q.held = 0;
                return End::Failed(e, heard_any);
            }
        };
        let heard = record(&mut q, &d, seen);
        heard_any |= heard.is_some();
        shared.show(&q);
        match heard {
            Some(l) => levels.set_out(l),
            None if !q.playing() => levels.set_out(0.0),
            None => {}
        }
        if p.leave {
            q.held = 0;
            return End::Leave;
        }
        let wait = if q.samples.is_empty() {
            let left = idle.saturating_sub(quiet.get_or_insert_with(Instant::now).elapsed());
            if left.is_zero() {
                // Decided under the lock: a `play` from here on starts a new thread.
                q.thread = false;
                levels.set_out(0.0);
                drop(q);
                let _ = out.stop();
                return End::Idle;
            }
            left
        } else {
            quiet = None;
            if q.paused { HELD } else { TICK }
        };
        if q.version == p.version {
            q = match shared.wake.wait_timeout(q, wait) {
                Ok((q, _)) => q,
                Err(p) => p.into_inner().0,
            };
        }
    }
}

/// The speaker thread: open a stream, play, and open one again on another
/// device, or (the default device if the chosen one went) when it fails.
fn speak(shared: &Shared, open: &OpenOutput, idle: Duration, log: fn(&str)) {
    // Failures in a row with nothing heard in between: the second gives up.
    let mut failed = 0;
    loop {
        let (device, switches) = {
            let q = shared.lock();
            if q.quit {
                return;
            }
            (q.device.clone(), q.switches)
        };
        let mut out = match open_either(device.as_deref(), |id| open(id), log, "speaker") {
            Ok(o) => o,
            Err(e) => {
                log(&format!("speaker: did not open: {e}"));
                if give_up(shared, switches) {
                    return;
                }
                continue;
            }
        };
        log("speaker: open");
        let ended = run(shared, out.as_mut(), idle, switches);
        drop(out);
        match ended {
            End::Idle => return log("speaker: closed"),
            End::Leave => failed = 0,
            End::Failed(e, heard) => {
                failed = if heard { 1 } else { failed + 1 };
                if failed > 1 {
                    log(&format!("speaker: failed: {e}"));
                    if give_up(shared, switches) {
                        return;
                    }
                    failed = 0;
                } else {
                    log(&format!("speaker: failed, opening it again: {e}"));
                }
            }
        }
    }
}

/// No stream to play on: the voice goes, so nothing waits on it. Unless
/// another device was chosen meanwhile: that one is tried (false).
fn give_up(shared: &Shared, switches: u64) -> bool {
    let mut q = shared.lock();
    if q.switches != switches && !q.quit {
        return false;
    }
    q.samples.clear();
    q.held = 0;
    q.thread = false;
    shared.levels.set_out(0.0);
    shared.show(&q);
    true
}

/// The speaker: the agent's voice, queued, played by a thread that holds a
/// stream only while there is something to play.
pub struct Player {
    shared: Arc<Shared>,
    open: OpenOutput,
    /// Threads that may still be letting go of a stream.
    threads: Vec<Joinable>,
    log: fn(&str),
    idle: Duration,
}

impl Player {
    pub fn new(levels: Arc<Levels>, open: OpenOutput, log: fn(&str)) -> Player {
        Player {
            shared: Arc::new(Shared {
                queue: Mutex::default(),
                wake: Condvar::new(),
                levels,
            }),
            open,
            threads: Vec::new(),
            log,
            idle: IDLE,
        }
    }

    /// A thread for the queued voice; `thread` is already on. One that has
    /// decided to end closes its own stream: it is not waited for.
    fn spawn(&mut self) {
        self.threads.retain(|t| !t.is_finished());
        let (shared, open, idle, log) = (self.shared.clone(), self.open.clone(), self.idle, self.log);
        match joinable("freefall-speaker", move || speak(&shared, &open, idle, log)) {
            Ok(t) => self.threads.push(t),
            Err(e) => {
                (self.log)(&format!("speaker thread: {e}"));
                let mut q = self.shared.lock();
                q.samples.clear();
                q.held = 0;
                q.thread = false;
                self.shared.changed(&mut q);
            }
        }
    }
}

impl Speaker for Player {
    fn play(&mut self, pcm: &[u8]) {
        let start = {
            let mut q = self.shared.lock();
            q.samples
                .extend(pcm.chunks_exact(2).map(|b| i16::from_le_bytes([b[0], b[1]])));
            let start = !q.thread && !q.samples.is_empty();
            q.thread |= start;
            self.shared.changed(&mut q);
            start
        };
        if start {
            self.spawn();
        }
    }

    fn pause(&mut self, on: bool) {
        let mut q = self.shared.lock();
        q.paused = on;
        self.shared.changed(&mut q);
    }

    fn flush(&mut self) {
        let mut q = self.shared.lock();
        q.flush();
        self.shared.changed(&mut q);
    }

    /// What is still to be heard goes on, on the new device; the thread
    /// moves there itself.
    fn set_device(&mut self, id: Option<String>) {
        let mut q = self.shared.lock();
        if q.device != id {
            q.device = id;
            q.switches += 1;
            self.shared.changed(&mut q);
        }
    }
}

impl Drop for Player {
    fn drop(&mut self) {
        let mut q = self.shared.lock();
        q.quit = true;
        self.shared.changed(&mut q);
        drop(q);
        let by = Instant::now() + LET_GO;
        for t in self.threads.drain(..) {
            t.join_by(by);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc::Receiver;

    fn quiet(_: &str) {}

    /// The devices an opener was asked for, in order.
    type Asked = Arc<Mutex<Vec<Option<String>>>>;

    /// Wait for `f`, at most a second.
    fn until(mut f: impl FnMut() -> bool) -> bool {
        let end = Instant::now() + Duration::from_secs(1);
        while Instant::now() < end {
            if f() {
                return true;
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        f()
    }

    fn pcm(samples: impl IntoIterator<Item = i16>) -> Vec<u8> {
        samples.into_iter().flat_map(i16::to_le_bytes).collect()
    }

    // ---- microphone

    /// After `sound` packets of 10 ms: silence for good, nothing, or an error.
    #[derive(Clone, Copy)]
    enum Then {
        Silence,
        Nothing,
        Fail,
        /// A read that takes this long, then fails (a stuck audio service).
        Stuck(Duration),
    }

    struct FakeIn {
        sound: usize,
        then: Then,
        /// One packet per look, as with a 10 ms device period.
        given: bool,
    }

    impl Input for FakeIn {
        fn read(&mut self, buf: &mut Vec<u8>) -> Result<Packet, String> {
            if std::mem::take(&mut self.given) {
                return Ok(Packet::None);
            }
            self.given = true;
            if self.sound > 0 {
                self.sound -= 1;
                buf.extend(pcm([1000i16; 240]));
                return Ok(Packet::Sound);
            }
            match self.then {
                Then::Silence => {
                    buf.extend([0u8; 480]);
                    Ok(Packet::Silent)
                }
                Then::Nothing => Ok(Packet::None),
                Then::Fail => Err("the microphone was unplugged or turned off".into()),
                Then::Stuck(t) => {
                    std::thread::sleep(t);
                    Err("the microphone stopped working".into())
                }
            }
        }
    }

    /// A microphone on fake streams; the devices in `gone` do not open.
    fn mic(sound: usize, then: Then, gone: &'static [&'static str]) -> (Microphone, Receiver<Command>, Asked) {
        let (tx, rx) = channel();
        let asked = Asked::default();
        let a = asked.clone();
        let open: OpenInput = Arc::new(move |id: Option<&str>| -> Result<Box<dyn Input>, String> {
            a.lock().unwrap().push(id.map(str::to_string));
            if id.is_some_and(|id| gone.contains(&id)) {
                return Err("not connected".into());
            }
            Ok(Box::new(FakeIn {
                sound,
                then,
                given: false,
            }))
        });
        (Microphone::new(tx, Arc::default(), open, quiet), rx, asked)
    }

    fn lost(rx: &Receiver<Command>) -> Vec<String> {
        rx.try_iter()
            .filter_map(|c| if let Command::MicLost(r) = c { Some(r) } else { None })
            .collect()
    }

    #[test]
    fn a_lost_microphone_says_so_once_and_the_next_open_starts_anew() {
        let (mut m, rx, asked) = mic(8, Then::Fail, &[]);
        m.open().unwrap();
        assert!(until(|| !m.is_open()), "the thread ends with its stream");
        std::thread::sleep(Duration::from_millis(30));
        let all: Vec<Command> = rx.try_iter().collect();
        let chunks = all.iter().filter(|c| matches!(c, Command::Audio(_))).count();
        assert_eq!(chunks, 2, "8 packets of 10 ms are two chunks");
        assert_eq!(
            all.last(),
            Some(&Command::MicLost("the microphone was unplugged or turned off".into())),
            "after the sound"
        );
        assert_eq!(all.iter().filter(|c| matches!(c, Command::MicLost(_))).count(), 1);
        m.open().unwrap();
        assert_eq!(asked.lock().unwrap().len(), 2, "open() opened a new stream");
    }

    #[test]
    fn closing_the_microphone_is_not_a_loss() {
        let (mut m, rx, _) = mic(2, Then::Silence, &[]);
        // Silent packets are packets: a stall is none at all.
        m.stall = Duration::from_millis(50);
        m.open().unwrap();
        std::thread::sleep(Duration::from_millis(150));
        assert!(m.is_open());
        m.close();
        assert!(!m.is_open());
        let all: Vec<Command> = rx.try_iter().collect();
        assert!(
            all.iter().any(|c| matches!(c, Command::Audio(_))),
            "silence is sent too"
        );
        assert!(!all.iter().any(|c| matches!(c, Command::MicLost(_))), "{all:?}");
    }

    #[test]
    fn a_stream_that_delivers_nothing_is_lost() {
        let (mut m, rx, _) = mic(3, Then::Nothing, &[]);
        m.stall = Duration::from_millis(100);
        m.open().unwrap();
        assert!(until(|| !m.is_open()));
        m.close();
        assert_eq!(lost(&rx), ["the microphone stopped sending sound"]);
    }

    #[test]
    fn closing_a_stuck_microphone_does_not_wait_for_it() {
        let (mut m, rx, _) = mic(0, Then::Stuck(Duration::from_millis(500)), &[]);
        m.open().unwrap();
        std::thread::sleep(Duration::from_millis(50));
        let t = Instant::now();
        m.close();
        assert!(t.elapsed() < Duration::from_millis(400), "{:?}", t.elapsed());
        std::thread::sleep(Duration::from_millis(600));
        assert!(lost(&rx).is_empty(), "closed: its failure is no loss");
    }

    #[test]
    fn a_chosen_microphone_that_is_gone_falls_back_and_stays_chosen() {
        let (mut m, _rx, asked) = mic(0, Then::Silence, &["{usb}"]);
        m.set_device(Some("{usb}".into())).unwrap();
        m.open().unwrap();
        assert!(m.is_open(), "the default opened");
        m.close();
        m.open().unwrap();
        assert_eq!(
            *asked.lock().unwrap(),
            [Some("{usb}".into()), None, Some("{usb}".into()), None],
            "the choice is tried first every time"
        );
    }

    // ---- speaker

    #[derive(Default)]
    struct Dev {
        /// In the stream, not played yet.
        held: VecDeque<i16>,
        /// What the device played, in order.
        heard: Vec<i16>,
        running: bool,
        /// Plays all it holds whenever it is asked for its padding.
        fast: bool,
        opens: usize,
        closes: usize,
        /// The stream that plays: an old one may still be letting go.
        stream: usize,
        /// The next call fails.
        fail: bool,
        /// When a running stream last stopped.
        silenced: Option<Instant>,
    }

    impl Dev {
        /// The device plays `n` samples, if it runs.
        fn play(&mut self, n: usize) {
            if self.running {
                let n = n.min(self.held.len());
                let played: Vec<i16> = self.held.drain(..n).collect();
                self.heard.extend(played);
            }
        }
    }

    type Device = Arc<Mutex<Dev>>;

    /// One look at the device, under one lock.
    fn on<R>(dev: &Device, f: impl FnOnce(&mut Dev) -> R) -> R {
        f(&mut dev.lock().unwrap())
    }

    struct FakeOut {
        dev: Device,
        cap: usize,
        id: usize,
    }

    impl FakeOut {
        /// The device, for the stream that plays (None: an old one letting go).
        fn dev(&self) -> Result<Option<MutexGuard<'_, Dev>>, String> {
            let mut d = self.dev.lock().unwrap();
            if std::mem::take(&mut d.fail) {
                return Err("padding: the device was unplugged".into());
            }
            Ok((d.stream == self.id).then_some(d))
        }
    }

    impl Output for FakeOut {
        fn capacity(&self) -> usize {
            self.cap
        }
        fn padding(&mut self) -> Result<usize, String> {
            let Some(mut d) = self.dev()? else { return Ok(0) };
            if d.fast {
                d.play(usize::MAX);
            }
            Ok(d.held.len())
        }
        fn write(&mut self, s: &[i16]) -> Result<(), String> {
            let cap = self.cap;
            let mut d = self.dev()?.expect("an old stream is not written to");
            assert!(d.held.len() + s.len() <= cap, "more than the stream holds");
            d.held.extend(s);
            Ok(())
        }
        fn start(&mut self) -> Result<(), String> {
            let mut d = self.dev()?.expect("an old stream is not started");
            assert!(!d.running, "started twice");
            d.running = true;
            Ok(())
        }
        fn stop(&mut self) -> Result<(), String> {
            if let Some(mut d) = self.dev()?
                && std::mem::take(&mut d.running)
            {
                d.silenced = Some(Instant::now());
            }
            Ok(())
        }
        fn reset(&mut self) -> Result<(), String> {
            if let Some(mut d) = self.dev()? {
                assert!(!d.running, "reset while running");
                d.held.clear();
            }
            Ok(())
        }
    }

    impl Drop for FakeOut {
        fn drop(&mut self) {
            let mut d = self.dev.lock().unwrap();
            d.closes += 1;
            if d.stream == self.id {
                d.running = false;
                d.held.clear();
            }
        }
    }

    fn out(cap: usize) -> (FakeOut, Device) {
        let dev = Device::default();
        (
            FakeOut {
                dev: dev.clone(),
                cap,
                id: 0,
            },
            dev,
        )
    }

    fn queue(n: i16) -> Queue {
        Queue {
            samples: (0..n).collect(),
            ..Queue::default()
        }
    }

    /// The speaker thread's state between looks.
    #[derive(Default)]
    struct Look {
        running: bool,
        seen: u64,
    }

    impl Look {
        /// Plan under the lock, call the stream without it, record under it.
        fn once(&mut self, q: &mut Queue, out: &mut FakeOut) {
            let p = plan(q, out.capacity(), 0);
            let d = act(&p, out, &mut self.running, &mut self.seen).unwrap();
            record(q, &d, self.seen);
        }
    }

    #[test]
    fn a_pause_holds_the_voice_and_it_goes_on_from_the_same_sample() {
        let (mut o, dev) = out(480);
        let (mut q, mut l) = (queue(2000), Look::default());
        l.once(&mut q, &mut o);
        assert!(l.running && on(&dev, |d| d.held.len()) == 480, "the stream is full");
        on(&dev, |d| d.play(300));
        q.paused = true;
        l.once(&mut q, &mut o);
        assert!(!l.running && !on(&dev, |d| d.running), "paused: stopped at once");
        on(&dev, |d| d.play(100));
        assert_eq!(on(&dev, |d| d.heard.len()), 300, "nothing plays while paused");
        assert_eq!(q.samples.len(), 1700, "the 180 in the stream are still to be heard");
        q.paused = false;
        while !q.samples.is_empty() {
            l.once(&mut q, &mut o);
            on(&dev, |d| d.play(160));
        }
        assert_eq!(
            on(&dev, |d| d.heard.clone()),
            (0..2000).collect::<Vec<i16>>(),
            "nothing lost, nothing twice"
        );
    }

    #[test]
    fn a_flush_drops_what_the_stream_holds() {
        let (mut o, dev) = out(480);
        let (mut q, mut l) = (queue(2000), Look::default());
        l.once(&mut q, &mut o);
        on(&dev, |d| d.play(100));
        q.flush();
        l.once(&mut q, &mut o);
        assert!(
            on(&dev, |d| d.held.is_empty() && d.heard.len() == 100),
            "only what had played"
        );
        q.samples.extend([7i16; 50]);
        l.once(&mut q, &mut o);
        on(&dev, |d| d.play(50));
        assert_eq!(
            on(&dev, |d| d.heard[100..].to_vec()),
            [7i16; 50],
            "the next voice plays"
        );
    }

    #[test]
    fn a_flush_during_a_write_drops_what_was_written_too() {
        let (mut o, dev) = out(480);
        let (mut q, mut l) = (queue(2000), Look::default());
        l.once(&mut q, &mut o);
        on(&dev, |d| d.play(100));
        // The look plans to write 480.., then the flush comes while it writes.
        let p = plan(&q, 480, 0);
        q.flush();
        let d = act(&p, &mut o, &mut l.running, &mut l.seen).unwrap();
        assert_eq!(d.written, 100, "it did write");
        assert_eq!(record(&mut q, &d, l.seen), None, "none of it counts");
        assert!(q.samples.is_empty() && q.held == 0);
        l.once(&mut q, &mut o);
        assert!(on(&dev, |d| d.held.is_empty() && !d.running), "the next look drops it");
        q.samples.extend([7i16; 50]);
        l.once(&mut q, &mut o);
        on(&dev, |d| d.play(usize::MAX));
        let heard: Vec<i16> = (0..100).chain([7; 50]).collect();
        assert_eq!(on(&dev, |d| d.heard.clone()), heard, "what was written is never heard");
    }

    #[test]
    fn a_pause_during_a_write_still_holds_the_voice() {
        let (mut o, dev) = out(480);
        let (mut q, mut l) = (queue(2000), Look::default());
        l.once(&mut q, &mut o);
        on(&dev, |d| d.play(300));
        // The look plans to write, then the pause comes while it writes.
        let p = plan(&q, 480, 0);
        q.paused = true;
        let d = act(&p, &mut o, &mut l.running, &mut l.seen).unwrap();
        record(&mut q, &d, l.seen);
        assert_eq!(q.held, 480, "what it wrote is in the stream");
        l.once(&mut q, &mut o);
        assert!(!on(&dev, |d| d.running), "the next look stops it");
        on(&dev, |d| d.play(100));
        q.paused = false;
        while !q.samples.is_empty() {
            l.once(&mut q, &mut o);
            on(&dev, |d| d.play(160));
        }
        assert_eq!(
            on(&dev, |d| d.heard.clone()),
            (0..2000).collect::<Vec<i16>>(),
            "nothing lost, nothing twice"
        );
    }

    #[test]
    fn the_stream_is_kept_full() {
        let (mut o, dev) = out(4800);
        let (mut q, mut l) = (queue(24_000), Look::default());
        l.once(&mut q, &mut o);
        // A late wake-up: 160 ms went by, the stream still had 40.
        on(&dev, |d| d.play(3840));
        l.once(&mut q, &mut o);
        assert_eq!(on(&dev, |d| d.held.len()), 4800);
        assert_eq!(q.held, 4800);
        assert_eq!(q.samples.len(), 24_000 - 3840);
    }

    /// A player on fake streams, all on one device; those in `gone` do not open.
    fn player(cap: usize, fast: bool, gone: &'static [&'static str]) -> (Player, Device, Asked) {
        let dev = Arc::new(Mutex::new(Dev { fast, ..Dev::default() }));
        let asked = Asked::default();
        let (d, a) = (dev.clone(), asked.clone());
        let open: OpenOutput = Arc::new(move |id: Option<&str>| -> Result<Box<dyn Output>, String> {
            a.lock().unwrap().push(id.map(str::to_string));
            if id.is_some_and(|id| gone.contains(&id)) {
                return Err("not connected".into());
            }
            let id = on(&d, |g| {
                // An old stream may still be closing, but it holds no voice.
                assert!(g.held.is_empty(), "the stream before still holds voice");
                g.running = false;
                g.opens += 1;
                g.stream = g.opens;
                g.stream
            });
            Ok(Box::new(FakeOut {
                dev: d.clone(),
                cap,
                id,
            }))
        });
        (Player::new(Arc::default(), open, quiet), dev, asked)
    }

    #[test]
    fn pause_and_flush_silence_the_voice_within_50_ms() {
        let (mut p, dev, _) = player(4800, false, &[]);
        let levels = p.shared.levels.clone();
        p.play(&pcm(0..20_000));
        assert!(until(|| on(&dev, |d| d.running)));
        assert!(levels.playing());
        let t = Instant::now();
        p.pause(true);
        assert!(!levels.playing(), "not Speaking while paused");
        assert!(until(|| on(&dev, |d| d.silenced.is_some())));
        let silent = on(&dev, |d| d.silenced.unwrap()) - t;
        assert!(silent < Duration::from_millis(50), "{silent:?}");
        assert_eq!(on(&dev, |d| d.held.len()), 4800, "kept for later");

        p.pause(false);
        assert!(levels.playing());
        assert!(until(|| on(&dev, |d| d.running)));
        on(&dev, |d| d.silenced = None);
        let t = Instant::now();
        p.flush();
        assert!(!levels.playing());
        assert!(until(|| on(&dev, |d| d.held.is_empty() && !d.running)));
        let silent = on(&dev, |d| d.silenced.unwrap()) - t;
        assert!(silent < Duration::from_millis(50), "{silent:?}");
    }

    #[test]
    fn the_stream_closes_after_the_last_sound_and_the_next_reply_plays_whole() {
        let (mut p, dev, _) = player(480, true, &[]);
        p.idle = Duration::from_millis(50);
        let levels = p.shared.levels.clone();
        p.play(&pcm(0..1000));
        assert!(until(|| on(&dev, |d| d.heard.len()) == 1000));
        assert!(until(|| !levels.playing()), "all heard: not Speaking");
        assert!(until(|| on(&dev, |d| d.closes) == 1), "closed when idle");
        p.play(&pcm(1000..3000));
        assert!(levels.playing());
        assert!(until(|| on(&dev, |d| d.heard.len()) == 3000));
        assert_eq!(on(&dev, |d| d.opens), 2);
        assert_eq!(on(&dev, |d| d.heard.clone()), (0..3000).collect::<Vec<i16>>());
    }

    #[test]
    fn a_reply_that_comes_as_the_stream_closes_still_plays() {
        let (mut p, dev, _) = player(480, true, &[]);
        p.idle = Duration::from_millis(2);
        let mut next = 0i16;
        for i in 0..120 {
            p.play(&pcm(next..next + 10));
            next += 10;
            assert!(
                until(|| on(&dev, |d| d.heard.len()) == next as usize),
                "reply {i} played whole"
            );
            // 2 ms of nothing to play and the thread ends: the next reply
            // comes around that moment.
            std::thread::sleep(Duration::from_micros(100 * (i % 40)));
        }
        assert_eq!(on(&dev, |d| d.heard.clone()), (0..next).collect::<Vec<i16>>());
        assert!(on(&dev, |d| d.opens) > 1, "the stream closed in between");
        assert!(until(|| !p.shared.levels.playing()));
    }

    #[test]
    fn a_chosen_speaker_that_is_gone_falls_back_and_stays_chosen() {
        let (mut p, dev, asked) = player(480, true, &["{phones}"]);
        p.idle = Duration::from_millis(10);
        p.set_device(Some("{phones}".into()));
        p.play(&pcm(0..100));
        assert!(until(|| on(&dev, |d| d.heard.len()) == 100), "the default plays it");
        assert!(until(|| on(&dev, |d| d.closes) == 1));
        p.play(&pcm(0..100));
        assert!(until(|| on(&dev, |d| d.heard.len()) == 200));
        assert_eq!(
            *asked.lock().unwrap(),
            [Some("{phones}".into()), None, Some("{phones}".into()), None]
        );
    }

    #[test]
    fn a_new_speaker_goes_on_where_the_old_one_was() {
        let (mut p, dev, asked) = player(480, false, &[]);
        p.play(&pcm(0..2000));
        assert!(until(|| on(&dev, |d| d.running)));
        on(&dev, |d| d.play(300));
        p.set_device(Some("{phones}".into()));
        assert!(until(|| on(&dev, |d| d.opens == 2 && d.running)));
        assert_eq!(
            on(&dev, |d| d.held.front().copied()),
            Some(300),
            "from the first sample not heard"
        );
        assert_eq!(*asked.lock().unwrap(), [None, Some("{phones}".into())]);
    }

    #[test]
    fn a_speaker_that_fails_while_playing_opens_again() {
        let (mut p, dev, _) = player(480, false, &[]);
        p.play(&pcm(0..2000));
        assert!(until(|| on(&dev, |d| d.running)));
        on(&dev, |d| d.fail = true);
        assert!(until(|| on(&dev, |d| d.opens == 2 && d.running)), "opened again");
        assert!(until(|| on(&dev, |d| {
            d.play(100);
            d.heard.len() == 2000
        })));
        assert_eq!(on(&dev, |d| d.heard.clone()), (0..2000).collect::<Vec<i16>>());
        assert!(until(|| !p.shared.levels.playing()));
    }

    #[test]
    fn a_speaker_that_does_not_open_drops_the_voice() {
        let levels: Arc<Levels> = Arc::default();
        let open: OpenOutput =
            Arc::new(|_: Option<&str>| -> Result<Box<dyn Output>, String> { Err("no speaker".into()) });
        let mut p = Player::new(levels.clone(), open, quiet);
        p.play(&pcm(0..100));
        assert!(until(|| !p.shared.lock().thread));
        assert!(!levels.playing(), "no speaker: not Speaking");
        assert!(p.shared.lock().samples.is_empty());
    }

    /// A stream whose Start and Stop take `slow` (a Bluetooth speaker waking
    /// up, a stuck audio service). It plays all it holds at once.
    struct Slow {
        slow: Duration,
        calls: Arc<SlowCalls>,
    }

    #[derive(Default)]
    struct SlowCalls {
        starts: AtomicU32,
        stops: AtomicU32,
        resets: AtomicU32,
        written: AtomicU32,
    }

    impl Output for Slow {
        fn capacity(&self) -> usize {
            4800
        }
        fn padding(&mut self) -> Result<usize, String> {
            Ok(0)
        }
        fn write(&mut self, s: &[i16]) -> Result<(), String> {
            self.calls.written.fetch_add(s.len() as u32, Ordering::SeqCst);
            Ok(())
        }
        fn start(&mut self) -> Result<(), String> {
            self.calls.starts.fetch_add(1, Ordering::SeqCst);
            std::thread::sleep(self.slow);
            Ok(())
        }
        fn stop(&mut self) -> Result<(), String> {
            self.calls.stops.fetch_add(1, Ordering::SeqCst);
            std::thread::sleep(self.slow);
            Ok(())
        }
        fn reset(&mut self) -> Result<(), String> {
            self.calls.resets.fetch_add(1, Ordering::SeqCst);
            Ok(())
        }
    }

    fn slow_player(slow: Duration) -> (Player, Arc<SlowCalls>) {
        let calls = Arc::new(SlowCalls::default());
        let c = calls.clone();
        let open: OpenOutput = Arc::new(move |_: Option<&str>| -> Result<Box<dyn Output>, String> {
            Ok(Box::new(Slow { slow, calls: c.clone() }))
        });
        (Player::new(Arc::default(), open, quiet), calls)
    }

    /// `f` returns at once, whatever the device is doing.
    fn quick(f: impl FnOnce()) {
        let t = Instant::now();
        f();
        assert!(t.elapsed() < Duration::from_millis(50), "{:?}", t.elapsed());
    }

    #[test]
    fn the_calls_never_wait_for_a_slow_device() {
        let (mut p, calls) = slow_player(Duration::from_millis(400));
        let levels = p.shared.levels.clone();
        p.play(&pcm(0..2000));
        assert!(
            until(|| calls.starts.load(Ordering::SeqCst) == 1),
            "Start takes 400 ms now"
        );
        quick(|| p.pause(true));
        assert!(!levels.playing());
        quick(|| p.flush());
        quick(|| p.play(&pcm(0..10)));
        assert!(!levels.playing(), "still paused");
        quick(|| p.set_device(Some("{phones}".into())));
        quick(|| p.pause(false));
        assert!(levels.playing());
        // The flush still counts once Start is back: the stream is reset.
        assert!(until(|| calls.resets.load(Ordering::SeqCst) >= 1));
        let t = Instant::now();
        drop(p);
        assert!(t.elapsed() < LET_GO + Duration::from_millis(100), "{:?}", t.elapsed());
    }

    #[test]
    fn a_reply_after_the_idle_close_does_not_wait_for_the_old_stream() {
        let (mut p, calls) = slow_player(Duration::from_millis(300));
        p.idle = Duration::from_millis(5);
        p.play(&pcm(0..10));
        // The idle close: the old thread is in Stop for 300 ms.
        assert!(until(|| calls.stops.load(Ordering::SeqCst) == 1));
        quick(|| p.play(&pcm(0..10)));
        assert!(p.shared.levels.playing());
        assert!(
            until(|| calls.written.load(Ordering::SeqCst) == 20),
            "a new stream plays the reply"
        );
    }

    #[test]
    fn the_speaker_goes_without_waiting_long_for_a_stuck_device() {
        let (mut p, calls) = slow_player(Duration::from_secs(3));
        p.play(&pcm(0..100));
        assert!(until(|| calls.starts.load(Ordering::SeqCst) == 1));
        let t = Instant::now();
        drop(p);
        assert!(t.elapsed() < LET_GO + Duration::from_millis(100), "{:?}", t.elapsed());
    }

    #[test]
    fn every_item_is_done_at_the_same_time_and_in_order() {
        let t = Instant::now();
        let got = each_at_once(&[1u64, 2, 3, 4, 5, 6, 7, 8], |n| {
            std::thread::sleep(Duration::from_millis(150));
            n * 10
        });
        assert!(t.elapsed() < Duration::from_millis(600), "{:?}", t.elapsed());
        assert_eq!(got, (1..=8).map(|n| Some(n * 10)).collect::<Vec<_>>());
    }
}
