//! Freefall for Windows: the tray app with a GUI, next to the CLI
//! (`freefall-windows`). The OS-neutral pieces compile and test on any OS;
//! the windows themselves are Windows-only, like the macOS app is macOS-only.

mod config;
mod history;
mod hotkey;
mod icon;

#[cfg(windows)]
mod app;
#[cfg(windows)]
mod platform;
#[cfg(windows)]
mod speech;
#[cfg(windows)]
mod theme;
#[cfg(windows)]
mod views;
#[cfg(windows)]
mod voice;
#[cfg(windows)]
mod worker;

#[cfg(windows)]
mod imp {
    use std::sync::Arc;

    use crate::app::App;
    use crate::config::{Config, Secrets};
    use crate::history::History;

    #[derive(Debug, Default)]
    struct Cli {
        fake: bool,
        brain: Option<String>,
        help: bool,
    }

    fn parse_cli(args: &[String]) -> Result<Cli, String> {
        let mut c = Cli::default();
        let mut i = 0;
        while i < args.len() {
            match args[i].as_str() {
                "--fake" => c.fake = true,
                "--brain" => {
                    i += 1;
                    let url = args.get(i).ok_or("--brain needs a ws:// URL")?;
                    if !(url.starts_with("ws://") || url.starts_with("wss://")) {
                        return Err(format!("not a WebSocket URL: {url}"));
                    }
                    c.brain = Some(url.clone());
                }
                "--help" | "-h" => c.help = true,
                other => return Err(format!("unknown argument: {other}")),
            }
            i += 1;
        }
        Ok(c)
    }

    pub fn main() -> Result<(), String> {
        let args: Vec<String> = std::env::args().skip(1).collect();
        let cli = parse_cli(&args)?;
        if cli.help {
            println!(
                "freefall-windows-gui [--fake] [--brain ws://127.0.0.1:8765/v1/session]\n\
                 \n\
                 Starts the Freefall tray app on Windows. Closing the window hides it to the tray;\n\
                 quit from the tray menu or the popover footer. --fake uses the fake backends\n\
                 (nothing on this PC is captured or touched)."
            );
            return Ok(());
        }
        // One instance: a second launch brings the running window to the front.
        if crate::platform::show_existing() {
            return Ok(());
        }
        let cfg = Config::load();
        let secrets = Secrets::load();
        let history = History::load();

        // wgpu (DirectX 12 / Vulkan) first; glow (OpenGL) as the fallback.
        // Old Intel drivers can leave Windows without a usable OpenGL 2.0,
        // and then a glow-only build exits at startup.
        let start = |renderer: eframe::Renderer,
                         fake: bool,
                         brain: Option<String>,
                         cfg: Config,
                         secrets: Secrets,
                         history: History|
         -> Result<(), eframe::Error> {
            let options = eframe::NativeOptions {
                viewport: egui::ViewportBuilder::default()
                    .with_title("Freefall")
                    .with_inner_size([380.0, 680.0])
                    .with_min_inner_size([360.0, 420.0])
                    .with_icon(Arc::new(crate::icon::egui_icon(64)))
                    .with_resizable(true),
                centered: true,
                renderer,
                ..Default::default()
            };
            eframe::run_native(
                "Freefall",
                options,
                Box::new(move |cc| {
                    Ok(Box::new(App::new(
                        cc.egui_ctx.clone(),
                        fake,
                        brain,
                        cfg,
                        secrets,
                        history,
                    )))
                }),
            )
        };
        match start(
            eframe::Renderer::Wgpu,
            cli.fake,
            cli.brain.clone(),
            cfg.clone(),
            secrets.clone(),
            history.clone(),
        ) {
            Ok(()) => Ok(()),
            Err(wgpu_err) => {
                eprintln!("freefall: the DirectX renderer failed ({wgpu_err}); trying OpenGL");
                start(
                    eframe::Renderer::Glow,
                    cli.fake,
                    cli.brain,
                    cfg,
                    secrets,
                    history,
                )
                .map_err(|glow_err| {
                    format!("the window could not start: DirectX: {wgpu_err}; OpenGL: {glow_err}")
                })
            }
        }
    }
}

fn main() {
    #[cfg(windows)]
    {
        if let Err(e) = imp::main() {
            eprintln!("freefall: {e}");
            std::process::exit(1);
        }
    }
    #[cfg(not(windows))]
    {
        println!("freefall-windows-gui runs on Windows only");
    }
}
