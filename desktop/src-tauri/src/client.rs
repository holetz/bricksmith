//! A loopback HTTP/1.0 GET with the run's Bearer token: the tray reads one JSON document from its
//! own child, so the standard library is enough and no HTTP crate rides along.

use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

/// How long a read may take before the tray counts the portal offline.
pub const TIMEOUT: Duration = Duration::from_secs(20);

/// The status code and body of an HTTP/1.x answer.
pub fn parse_response(raw: &[u8]) -> Result<(u16, String), String> {
    let text = String::from_utf8_lossy(raw);
    let (head, body) = text
        .split_once("\r\n\r\n")
        .ok_or("the portal answered no HTTP header")?;
    let status = head
        .lines()
        .next()
        .and_then(|line| line.split_whitespace().nth(1))
        .and_then(|code| code.parse().ok())
        .ok_or("the portal answered no HTTP status")?;
    Ok((status, body.to_string()))
}

/// `GET <path>` on `127.0.0.1:<port>` with `Authorization: Bearer <token>`; the body of a 200.
pub fn get(port: u16, path: &str, token: &str, timeout: Duration) -> Result<String, String> {
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let mut stream = TcpStream::connect_timeout(&address, timeout)
        .map_err(|err| format!("cannot reach the portal: {err}"))?;
    stream
        .set_read_timeout(Some(timeout))
        .and_then(|()| stream.set_write_timeout(Some(timeout)))
        .map_err(|err| err.to_string())?;
    let request = format!(
        "GET {path} HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {token}\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    stream
        .write_all(request.as_bytes())
        .map_err(|err| format!("cannot write to the portal: {err}"))?;
    let mut raw = Vec::new();
    stream
        .read_to_end(&mut raw)
        .map_err(|err| format!("cannot read the portal: {err}"))?;
    match parse_response(&raw)? {
        (200, body) => Ok(body),
        (status, _) => Err(format!("the portal answered {status} for {path}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::BufRead;
    use std::net::TcpListener;

    /// Serves one answer and returns what the client sent.
    fn serve_once(answer: &'static str) -> (u16, std::thread::JoinHandle<String>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let handle = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            let mut reader = std::io::BufReader::new(stream.try_clone().unwrap());
            let mut request = String::new();
            loop {
                let mut line = String::new();
                reader.read_line(&mut line).unwrap();
                if line == "\r\n" || line.is_empty() {
                    break;
                }
                request.push_str(&line);
            }
            stream.write_all(answer.as_bytes()).unwrap();
            request
        });
        (port, handle)
    }

    #[test]
    fn sends_the_token_and_reads_the_body() {
        let (port, server) = serve_once(
            "HTTP/1.0 200 OK\r\ncontent-type: application/json\r\n\r\n{\"state\":\"ok\"}",
        );
        let body = get(port, "/api/summary", "tok", TIMEOUT).unwrap();
        assert_eq!(body, "{\"state\":\"ok\"}");
        let request = server.join().unwrap();
        assert!(
            request.starts_with("GET /api/summary HTTP/1.0\r\n"),
            "{request}"
        );
        assert!(request.contains("Authorization: Bearer tok\r\n"));
        assert!(request.contains(&format!("Host: 127.0.0.1:{port}\r\n")));
    }

    #[test]
    fn a_refused_read_is_an_error() {
        let (port, server) = serve_once("HTTP/1.1 401 Unauthorized\r\n\r\n{}");
        let error = get(port, "/api/summary", "bad", TIMEOUT).unwrap_err();
        assert!(error.contains("401"), "{error}");
        server.join().unwrap();
    }

    #[test]
    fn nobody_listening_is_an_error() {
        let port = TcpListener::bind("127.0.0.1:0")
            .unwrap()
            .local_addr()
            .unwrap()
            .port();
        assert!(get(port, "/api/summary", "t", Duration::from_secs(2)).is_err());
    }

    #[test]
    fn parses_status_and_body() {
        assert_eq!(
            parse_response(b"HTTP/1.1 200 OK\r\nx: y\r\n\r\nbody").unwrap(),
            (200, "body".to_string())
        );
        assert!(parse_response(b"garbage").is_err());
    }
}
