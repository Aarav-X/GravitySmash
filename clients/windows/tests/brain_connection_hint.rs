use std::net::TcpListener;
use std::process::Command;

#[test]
fn missing_brain_error_explains_how_to_start_the_msi_brain() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("ws://{}/v1/session", listener.local_addr().unwrap());
    drop(listener);

    let output = Command::new(env!("CARGO_BIN_EXE_freefall-windows"))
        .args(["--fake", "--brain", &url])
        .output()
        .unwrap();
    let error = String::from_utf8(output.stderr).unwrap();
    assert_eq!(output.status.code(), Some(1));
    assert!(error.contains("cannot reach the brain:"), "{error}");
    assert!(error.contains("freefall-brain.cmd"), "{error}");
    assert!(error.contains("installation folder"), "{error}");
}

#[test]
fn a_connected_non_websocket_server_reports_a_handshake_failure() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("ws://{}/v1/session", listener.local_addr().unwrap());
    let peer = std::thread::spawn(move || {
        let (connection, _) = listener.accept().unwrap();
        connection.shutdown(std::net::Shutdown::Both).unwrap();
    });
    let output = Command::new(env!("CARGO_BIN_EXE_freefall-windows"))
        .args(["--fake", "--brain", &url])
        .output()
        .unwrap();
    peer.join().unwrap();
    let error = String::from_utf8(output.stderr).unwrap();
    assert_eq!(output.status.code(), Some(1));
    assert!(error.contains("handshake failed:"), "{error}");
    assert!(!error.contains("freefall-brain.cmd"), "{error}");
}
