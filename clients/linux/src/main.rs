fn main() {
    if std::env::args_os().nth(1).is_some_and(|arg| arg == "windows") {
        if let Err(reason) = freefall_linux::x11::windows() {
            eprintln!("{reason}");
            std::process::exit(1);
        }
        return;
    }
    std::process::exit(freefall_client_core::runner::main(freefall_linux::CLIENT_NAME, freefall_linux::real_backends));
}
