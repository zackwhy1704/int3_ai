//! The launcher's half of /launcher/* (backend/app/launcher/routes.py), and its device session.
//!
//! Token handling (docs/LAUNCHER_AUTH_NOTE.md; M0 token model):
//!   * refresh token (30 d, rotating, reuse revokes the device): OS credential store only;
//!   * access token (15 min): process memory only;
//!   * desktop token (12 h, per launch): handed straight to registry.rs for Hermes's
//!     connections.json and never kept here.
//! None of them is ever returned to the web page.

use serde_json::{json, Value};
use std::sync::Mutex;
use url::Url;

pub const KEYRING_SERVICE: &str = "int3Launcher";

#[derive(Debug)]
pub enum ApiError {
    /// Signed out: no refresh token, or the server rejected it (device revoked).
    SignedOut,
    Http(u16, String),
    Network(String),
    Other(String),
}

impl std::fmt::Display for ApiError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ApiError::SignedOut => write!(f, "signed out"),
            ApiError::Http(code, detail) => write!(f, "server answered {code}: {detail}"),
            ApiError::Network(e) => write!(f, "cannot reach the server ({e})"),
            ApiError::Other(e) => write!(f, "{e}"),
        }
    }
}

/// True for https, or http on loopback only (local stack / tests). Every URL the server hands us
/// (backend, key-entry link) passes this before it is written into Hermes or opened.
pub fn is_secure_url(url: &Url) -> bool {
    let loopback = matches!(url.host_str().unwrap_or_default(), "127.0.0.1" | "localhost" | "[::1]");
    url.scheme() == "https" || (url.scheme() == "http" && loopback)
}

/// `<server>/invite#<code>` (backend/app/launcher/admin.py prints this). The server is the link's
/// origin; https is required except on loopback (local stack / tests).
pub fn parse_invite(link: &str) -> Result<(String, String), String> {
    let url = Url::parse(link.trim()).map_err(|_| "That is not an invite link.".to_string())?;
    let code = url.fragment().unwrap_or_default().trim().to_string();
    if url.path().trim_end_matches('/') != "/invite" || !code.starts_with("cb_inv_") {
        return Err("That is not an invite link.".into());
    }
    if !is_secure_url(&url) {
        return Err("Invite links must use https.".into());
    }
    let server = url.origin().ascii_serialization();
    Ok((server, code))
}

/// M6 sign-in by email code: what the person is told. Plain, and never revealing whether an email exists.
pub const MSG_OFFLINE: &str = "Can't reach int3. Check your internet connection.";
pub const MSG_RATE_LIMITED: &str = "Too many attempts from this network. Try again in an hour.";
pub const MSG_CODE_DEAD: &str = "This code can't be used any more. Send a new code.";
pub const MSG_CODE_FORMAT: &str = "Enter the 6-digit code from the email.";
pub const MSG_NO_CHALLENGE: &str = "Send a code first.";

/// The message for a failed `email/start` or `email/verify` answer (status + JSON body).
/// The flag from GET /launcher/auth/email/available: only an explicit `true` counts.
pub fn email_flag(body: &Value) -> bool {
    body["email_signin_available"].as_bool() == Some(true)
}

pub fn email_error(status: u16, body: &Value) -> String {
    match status {
        401 => match body["attempts_left"].as_u64() {
            Some(n) if n > 0 => format!("That code isn't right. You have {n} {} left.", if n == 1 { "try" } else { "tries" }),
            _ => MSG_CODE_DEAD.into(),
        },
        429 => MSG_RATE_LIMITED.into(),
        409 => format!(
            "You're already signed in on {} devices. Sign one out (Account, Signed-in devices) on another PC, then try again.",
            body["max"].as_u64().unwrap_or(5)
        ),
        _ => format!("int3 couldn't do that right now (server answered {status}). Try again in a few minutes."),
    }
}

/// The 6 digits of a typed or pasted code ("123 456", "123-456" are fine), or None.
pub fn clean_code(typed: &str) -> Option<String> {
    let digits: String = typed.chars().filter(|c| !c.is_whitespace() && *c != '-').collect();
    (digits.len() == 6 && digits.chars().all(|c| c.is_ascii_digit())).then_some(digits)
}

pub struct Session {
    http: reqwest::Client,
    server: Mutex<Option<String>>,
    access: Mutex<Option<String>>,
    /// M6: (server, challenge id) of the code this launcher asked for. Memory only, never on disk or on the page.
    challenge: Mutex<Option<(String, String)>>,
    keyring_service: String,
}

impl Session {
    pub fn new(server: Option<String>) -> Self {
        Session {
            http: reqwest::Client::builder()
                .timeout(std::time::Duration::from_secs(20))
                // The API never redirects; following one could downgrade https to http.
                .redirect(reqwest::redirect::Policy::none())
                .build()
                .expect("http client"),
            server: Mutex::new(server),
            access: Mutex::new(None),
            challenge: Mutex::new(None),
            keyring_service: std::env::var("CB_LAUNCHER_KEYRING_SERVICE").unwrap_or_else(|_| KEYRING_SERVICE.into()),
        }
    }

    pub fn server(&self) -> Option<String> {
        self.server.lock().unwrap().clone()
    }

    fn entry(&self, server: &str) -> Result<keyring::Entry, ApiError> {
        keyring::Entry::new(&self.keyring_service, server).map_err(|e| ApiError::Other(e.to_string()))
    }

    pub fn has_refresh(&self) -> bool {
        self.server().map_or(false, |s| self.entry(&s).and_then(|e| e.get_password().map_err(|e| ApiError::Other(e.to_string()))).is_ok())
    }

    fn store_pair(&self, server: &str, pair: &Value) -> Result<(), ApiError> {
        let refresh = pair["refresh_token"].as_str().ok_or_else(|| ApiError::Other("no refresh token in reply".into()))?;
        self.entry(server)?.set_password(refresh).map_err(|e| ApiError::Other(e.to_string()))?;
        *self.access.lock().unwrap() = pair["access_token"].as_str().map(str::to_string);
        Ok(())
    }

    async fn call(&self, method: reqwest::Method, server: &str, path: &str, bearer: Option<&str>, body: Option<Value>) -> Result<Value, ApiError> {
        let mut req = self.http.request(method, format!("{server}{path}"));
        if let Some(t) = bearer {
            req = req.bearer_auth(t);
        }
        if let Some(b) = body {
            req = req.json(&b);
        }
        let resp = req.send().await.map_err(|e| ApiError::Network(e.without_url().to_string()))?;
        let status = resp.status().as_u16();
        let value: Value = resp.json().await.unwrap_or(Value::Null);
        if (200..300).contains(&status) {
            Ok(value)
        } else {
            Err(ApiError::Http(status, value["detail"].as_str().unwrap_or("").to_string()))
        }
    }

    /// Redeem an invite link: a new device session on this machine.
    pub async fn sign_in(&self, link: &str, device_label: &str) -> Result<String, ApiError> {
        let (server, code) = parse_invite(link).map_err(ApiError::Other)?;
        let pair = self
            .call(reqwest::Method::POST, &server, "/launcher/auth/invite", None,
                  Some(json!({"invite": code, "label": device_label, "platform": "windows"})))
            .await?;
        self.store_pair(&server, &pair)?;
        *self.server.lock().unwrap() = Some(server.clone());
        Ok(server)
    }

    /// An unauthenticated POST whose failure body matters (M6 email sign-in): (status, JSON body).
    async fn post_public(&self, server: &str, path: &str, body: Value) -> Result<(u16, Value), String> {
        let resp = self.http.post(format!("{server}{path}")).json(&body).send().await.map_err(|_| MSG_OFFLINE.to_string())?;
        let status = resp.status().as_u16();
        Ok((status, resp.json().await.unwrap_or(Value::Null)))
    }

    /// The server's public `email_signin_available` flag (mail configured and its sender healthy). Any failure
    /// (offline, an older server without the route, a slow answer) is "no": the launcher then opens on the
    /// invite screen, which always works.
    pub async fn email_signin_available(&self, server: &str) -> bool {
        let req = self.http.get(format!("{server}/launcher/auth/email/available")).timeout(std::time::Duration::from_secs(5));
        match req.send().await {
            Ok(r) if r.status().is_success() => r.json::<Value>().await.map_or(false, |v| email_flag(&v)),
            _ => false,
        }
    }

    /// M6: ask `server` to email a sign-in code. The answer is the same whether or not the email is an int3
    /// user's; the challenge id stays in this process. Returns {expires_in, resend_after} for the page.
    pub async fn email_start(&self, server: &str, email: &str, device_label: &str) -> Result<Value, String> {
        let email = email.trim();
        if email.is_empty() || !email.contains('@') {
            return Err("Enter your work email address.".into());
        }
        let (status, body) = self
            .post_public(server, "/launcher/auth/email/start", json!({"email": email, "label": device_label, "platform": "windows"}))
            .await?;
        if status != 200 {
            return Err(email_error(status, &body));
        }
        let challenge = body["challenge"].as_str().ok_or_else(|| email_error(502, &Value::Null))?.to_string();
        *self.challenge.lock().unwrap() = Some((server.to_string(), challenge));
        Ok(json!({"expires_in": body["expires_in"], "resend_after": body["resend_after"]}))
    }

    /// M6: send the typed code once for the pending challenge; on success this device is signed in.
    pub async fn email_verify(&self, typed: &str, device_label: &str) -> Result<String, String> {
        let code = clean_code(typed).ok_or_else(|| MSG_CODE_FORMAT.to_string())?;
        let (server, challenge) = self.challenge.lock().unwrap().clone().ok_or_else(|| MSG_NO_CHALLENGE.to_string())?;
        let (status, body) = self
            .post_public(&server, "/launcher/auth/email/verify",
                         json!({"challenge": challenge, "code": code, "label": device_label, "platform": "windows"}))
            .await?;
        if status != 200 {
            return Err(email_error(status, &body));
        }
        self.store_pair(&server, &body).map_err(|e| e.to_string())?;
        *self.challenge.lock().unwrap() = None;
        *self.server.lock().unwrap() = Some(server.clone());
        Ok(server)
    }

    /// "Use a different email": forget the pending challenge.
    pub fn forget_challenge(&self) {
        *self.challenge.lock().unwrap() = None;
    }

    async fn refresh(&self, server: &str) -> Result<String, ApiError> {
        let entry = self.entry(server)?;
        let refresh = entry.get_password().map_err(|_| ApiError::SignedOut)?;
        match self.call(reqwest::Method::POST, server, "/launcher/auth/refresh", None, Some(json!({"refresh_token": refresh}))).await {
            Ok(pair) => {
                self.store_pair(server, &pair)?;
                Ok(self.access.lock().unwrap().clone().unwrap_or_default())
            }
            Err(ApiError::Http(401, _)) => {
                // Revoked, expired or reused: this device is signed out for good.
                let _ = entry.delete_credential();
                *self.access.lock().unwrap() = None;
                Err(ApiError::SignedOut)
            }
            Err(e) => Err(e),
        }
    }

    /// An authenticated call; refreshes the access token once on 401.
    pub async fn authed(&self, method: reqwest::Method, path: &str, body: Option<Value>) -> Result<Value, ApiError> {
        let server = self.server().ok_or(ApiError::SignedOut)?;
        let access = self.access.lock().unwrap().clone();
        let access = match access {
            Some(a) => a,
            None => self.refresh(&server).await?,
        };
        match self.call(method.clone(), &server, path, Some(&access), body.clone()).await {
            Err(ApiError::Http(401, _)) => {
                let fresh = self.refresh(&server).await?;
                self.call(method, &server, path, Some(&fresh), body).await
            }
            other => other,
        }
    }

    /// Revoke this device on the server (best effort) and forget every local credential.
    pub async fn sign_out(&self) {
        if let Some(server) = self.server() {
            let _ = self.authed(reqwest::Method::POST, "/launcher/auth/revoke", None).await;
            if let Ok(e) = self.entry(&server) {
                let _ = e.delete_credential();
            }
        }
        *self.access.lock().unwrap() = None;
        *self.server.lock().unwrap() = None;
    }

    /// Unauthenticated reachability of the user's backend (/api/status is the one route the
    /// ingress passes without a token: ingress_auth.py).
    pub async fn backend_online(&self, url: &str) -> bool {
        self.http.get(format!("{}/api/status", url.trim_end_matches('/'))).send().await.map_or(false, |r| r.status().is_success())
    }
}

#[cfg(test)]
mod tests {
    use super::{clean_code, email_error, email_flag, is_secure_url, parse_invite, Session, MSG_CODE_DEAD, MSG_RATE_LIMITED};
    use serde_json::{json, Value};
    use url::Url;

    /// One-shot HTTP server on loopback answering every request with `status` and `body`.
    fn serve_once(status: &'static str, body: &'static str) -> String {
        use std::io::{Read, Write};
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = l.local_addr().unwrap();
        std::thread::spawn(move || {
            if let Ok((mut c, _)) = l.accept() {
                let mut buf = [0u8; 2048];
                let _ = c.read(&mut buf);
                let _ = write!(c, "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
            }
        });
        format!("http://{addr}")
    }

    #[test]
    fn email_sign_in_shows_only_on_an_explicit_true_from_the_server() {
        assert!(email_flag(&json!({"email_signin_available": true})));
        for v in [json!({"email_signin_available": false}), json!({"email_signin_available": "true"}), json!({}), Value::Null] {
            assert!(!email_flag(&v), "{v}");
        }
        let s = Session::new(None);
        let ask = |server: String| tauri::async_runtime::block_on(s.email_signin_available(&server));
        assert!(ask(serve_once("200 OK", r#"{"email_signin_available": true}"#)));
        assert!(!ask(serve_once("200 OK", r#"{"email_signin_available": false}"#)));
        assert!(!ask(serve_once("404 Not Found", r#"{"detail": "Not Found"}"#)), "an older server without the route");
        assert!(!ask(serve_once("200 OK", "not json")));
        let closed = { let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap(); format!("http://{}", l.local_addr().unwrap()) };
        assert!(!ask(closed), "server unreachable");
    }

    #[test]
    fn email_sign_in_errors_are_plain_and_count_down() {
        let wrong = |n| email_error(401, &json!({"error": "code_wrong_or_expired", "attempts_left": n}));
        assert_eq!(wrong(4), "That code isn't right. You have 4 tries left.");
        assert_eq!(wrong(1), "That code isn't right. You have 1 try left.");
        assert_eq!(wrong(0), MSG_CODE_DEAD);
        assert_eq!(email_error(401, &json!(null)), MSG_CODE_DEAD);
        assert_eq!(email_error(429, &json!({"error": "rate_limited"})), MSG_RATE_LIMITED);
        assert!(email_error(409, &json!({"error": "too_many_devices", "max": 5})).contains("signed in on 5 devices"));
        assert!(email_error(500, &json!(null)).contains("500"));
    }

    #[test]
    fn a_pasted_code_is_accepted_with_spaces_or_a_dash_and_nothing_else() {
        assert_eq!(clean_code("042917").as_deref(), Some("042917"));
        assert_eq!(clean_code(" 042 917 ").as_deref(), Some("042917"));
        assert_eq!(clean_code("042-917").as_deref(), Some("042917"));
        for bad in ["", "12345", "1234567", "12345a", "١٢٣٤٥٦"] {
            assert_eq!(clean_code(bad), None, "{bad}");
        }
    }

    #[test]
    fn invite_link_gives_server_and_code() {
        assert_eq!(
            parse_invite("https://brain.example.com/invite#cb_inv_abc").unwrap(),
            ("https://brain.example.com".to_string(), "cb_inv_abc".to_string())
        );
        assert_eq!(parse_invite(" http://127.0.0.1:8100/invite#cb_inv_x ").unwrap().0, "http://127.0.0.1:8100");
    }

    #[test]
    fn only_https_or_loopback_http_is_secure() {
        let ok = |u: &str| is_secure_url(&Url::parse(u).unwrap());
        assert!(ok("https://0123456789abcdef.app.int3labs.app"));
        assert!(ok("http://127.0.0.1:9432"));
        assert!(!ok("http://0123456789abcdef.app.int3labs.app"));
        assert!(!ok("http://127.0.0.1.evil.example"));
        assert!(!ok("ftp://127.0.0.1"));
    }

    #[test]
    fn rejects_plain_http_off_loopback_and_non_invites() {
        assert!(parse_invite("http://brain.example.com/invite#cb_inv_abc").is_err());
        assert!(parse_invite("https://brain.example.com/invite").is_err());
        assert!(parse_invite("https://brain.example.com/other#cb_inv_abc").is_err());
        assert!(parse_invite("https://brain.example.com/invite#token").is_err());
        assert!(parse_invite("cb_inv_abc").is_err());
    }
}
