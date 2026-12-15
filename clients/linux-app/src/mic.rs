//! The microphone while the talk key is held: a PipeWire capture stream,
//! converted to PCM16 24 kHz mono and handed to the session thread in
//! chunks. The stream exists only between key down and key up.

use std::sync::mpsc::{self, Sender};

/// Where audio chunks go (the session thread).
pub type Sink = Box<dyn Fn(Vec<u8>) + Send + 'static>;
use std::thread::{self, JoinHandle};
use std::time::Duration;

use crate::pcm::{self, Converter};

pub struct Mic {
    quit: pipewire::channel::Sender<()>,
    handle: Option<JoinHandle<()>>,
}

/// About 100 ms of 24 kHz PCM16 per chunk.
const CHUNK_BYTES: usize = 4800;

impl Mic {
    /// Start capturing; `sink` gets PCM16 LE 24 kHz mono bytes.
    pub fn start(sink: Sink) -> Result<Mic, String> {
        let (ready_tx, ready_rx) = mpsc::channel();
        let (quit, quit_rx) = pipewire::channel::channel();
        let handle = thread::Builder::new()
            .name("freefall-mic".into())
            .spawn(move || run(sink, ready_tx, quit_rx))
            .map_err(|e| format!("microphone thread: {e}"))?;
        match ready_rx.recv_timeout(Duration::from_secs(3)) {
            Ok(Ok(())) => Ok(Mic { quit, handle: Some(handle) }),
            Ok(Err(e)) => Err(e),
            Err(_) => Err("PipeWire did not start the microphone".into()),
        }
    }

    /// Stop and flush: every chunk is sent before this returns.
    pub fn stop(mut self) {
        let _ = self.quit.send(());
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

impl Drop for Mic {
    fn drop(&mut self) {
        let _ = self.quit.send(());
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

struct State {
    format: pipewire::spa::param::audio::AudioInfoRaw,
    conv: Converter,
    float: bool,
    pending: std::rc::Rc<std::cell::RefCell<Vec<u8>>>,
    sink: std::rc::Rc<Sink>,
}

fn run(sink: Sink, ready: Sender<Result<(), String>>, quit_rx: pipewire::channel::Receiver<()>) {
    use pipewire as pw;
    use pw::spa;

    let fail = |e: String| {
        let _ = ready.send(Err(e));
    };
    pw::init();
    let mainloop = match pw::main_loop::MainLoopRc::new(None) {
        Ok(l) => l,
        Err(e) => return fail(format!("PipeWire: {e}")),
    };
    let context = match pw::context::ContextRc::new(&mainloop, None) {
        Ok(c) => c,
        Err(e) => return fail(format!("PipeWire: {e}")),
    };
    let core = match context.connect_rc(None) {
        Ok(c) => c,
        Err(e) => return fail(format!("PipeWire is not running: {e}")),
    };
    let sink = std::rc::Rc::new(sink);
    let ml = mainloop.clone();
    let _quit = quit_rx.attach(mainloop.loop_(), move |()| ml.quit());

    let props = pw::properties::properties! {
        *pw::keys::MEDIA_TYPE => "Audio",
        *pw::keys::MEDIA_CATEGORY => "Capture",
        *pw::keys::MEDIA_ROLE => "Communication",
        *pw::keys::APP_NAME => "Freefall",
    };
    let stream = match pw::stream::StreamBox::new(&core, "freefall-push-to-talk", props) {
        Ok(s) => s,
        Err(e) => return fail(format!("PipeWire stream: {e}")),
    };
    let pending = std::rc::Rc::new(std::cell::RefCell::new(Vec::with_capacity(CHUNK_BYTES * 2)));
    let state = State {
        format: Default::default(),
        conv: Converter::new(pcm::OUT_RATE, 1),
        float: true,
        pending: pending.clone(),
        sink: sink.clone(),
    };
    let listener = stream
        .add_local_listener_with_user_data(state)
        .param_changed(|_, st, id, param| {
            let Some(param) = param else { return };
            if id != spa::param::ParamType::Format.as_raw() {
                return;
            }
            let Ok((mt, ms)) = spa::param::format_utils::parse_format(param) else { return };
            if mt != spa::param::format::MediaType::Audio || ms != spa::param::format::MediaSubtype::Raw {
                return;
            }
            if st.format.parse(param).is_ok() {
                st.float = st.format.format() != spa::param::audio::AudioFormat::S16LE;
                st.conv = Converter::new(st.format.rate(), st.format.channels());
            }
        })
        .process(|stream, st| {
            let Some(mut buffer) = stream.dequeue_buffer() else { return };
            let datas = buffer.datas_mut();
            let Some(d) = datas.first_mut() else { return };
            let (offset, size) = (d.chunk().offset() as usize, d.chunk().size() as usize);
            let Some(bytes) = d.data() else { return };
            let Some(bytes) = bytes.get(offset..offset.saturating_add(size)) else { return };
            let samples = if st.float { pcm::f32le_samples(bytes) } else { pcm::s16le_samples(bytes) };
            let out = st.conv.push(&samples);
            let mut p = st.pending.borrow_mut();
            p.extend(pcm::to_le_bytes(&out));
            if p.len() >= CHUNK_BYTES {
                (*st.sink)(std::mem::take(&mut *p));
            }
        })
        .register();
    let listener = match listener {
        Ok(l) => l,
        Err(e) => return fail(format!("PipeWire listener: {e}")),
    };

    let mut info = spa::param::audio::AudioInfoRaw::new();
    info.set_format(spa::param::audio::AudioFormat::F32LE);
    info.set_rate(pcm::OUT_RATE);
    info.set_channels(1);
    let obj = spa::pod::Object {
        type_: spa::utils::SpaTypes::ObjectParamFormat.as_raw(),
        id: spa::param::ParamType::EnumFormat.as_raw(),
        properties: info.into(),
    };
    let values: Vec<u8> = match spa::pod::serialize::PodSerializer::serialize(std::io::Cursor::new(Vec::new()), &spa::pod::Value::Object(obj)) {
        Ok(v) => v.0.into_inner(),
        Err(e) => return fail(format!("PipeWire format: {e:?}")),
    };
    let Some(pod) = spa::pod::Pod::from_bytes(&values) else { return fail("PipeWire format pod".into()) };
    let flags = pw::stream::StreamFlags::AUTOCONNECT | pw::stream::StreamFlags::MAP_BUFFERS;
    if let Err(e) = stream.connect(spa::utils::Direction::Input, None, flags, &mut [pod]) {
        return fail(format!("no microphone: {e}"));
    }
    let _ = ready.send(Ok(()));
    mainloop.run();
    let _ = stream.disconnect();
    drop(listener);
    // Whatever is left after the key went up.
    let rest = std::mem::take(&mut *pending.borrow_mut());
    if !rest.is_empty() {
        (*sink)(rest);
    }
}
