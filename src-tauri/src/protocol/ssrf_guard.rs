//! Strict SSRF validation with DNS resolution, private/reserved IP blocking,
//! IPv4-mapped IPv6 unwrapping, CGNAT blocking, and resolved IP pinning.

use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};

use url::Url;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ValidatedRemoteUrl {
    pub normalized_url: String,
    pub host: String,
    pub port: u16,
    pub resolved_addrs: Vec<SocketAddr>,
}

/// Checks whether an IP address belongs to loopback, private, link-local, CGNAT,
/// multicast, unspecified, ULA, or IPv4-mapped reserved ranges.
pub fn is_forbidden_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => is_forbidden_ipv4(v4),
        IpAddr::V6(v6) => {
            if let Some(mapped_v4) = v6.to_ipv4_mapped() {
                return is_forbidden_ipv4(mapped_v4);
            }
            if let Some(compat_v4) = v6.to_ipv4() {
                return is_forbidden_ipv4(compat_v4);
            }
            is_forbidden_ipv6(v6)
        }
    }
}

fn is_forbidden_ipv4(v4: Ipv4Addr) -> bool {
    let octets = v4.octets();
    let is_cgnat = octets[0] == 100 && (octets[1] & 0b1100_0000) == 64; // 100.64.0.0/10
    let is_benchmark = octets[0] == 198 && (octets[1] == 18 || octets[1] == 19); // 198.18.0.0/15
    let is_this_net = octets[0] == 0; // 0.0.0.0/8

    v4.is_private()
        || v4.is_loopback()
        || v4.is_link_local()
        || v4.is_multicast()
        || v4.is_broadcast()
        || v4.is_documentation()
        || v4.is_unspecified()
        || is_cgnat
        || is_benchmark
        || is_this_net
}

pub const ALLOWED_REMOTE_PORTS: &[u16] = &[80, 443, 8080, 8443];

fn is_forbidden_ipv6(v6: Ipv6Addr) -> bool {
    let segs = v6.segments();
    let seg0 = segs[0];
    let is_unique_local = (seg0 & 0xfe00) == 0xfc00; // fc00::/7
    let is_unicast_link_local = (seg0 & 0xffc0) == 0xfe80; // fe80::/10
    let is_site_local_deprecated = (seg0 & 0xffc0) == 0xfec0; // fec0::/10
    let is_nat64 = (seg0 == 0x0064 && segs[1] == 0xff9b)
        || (seg0 == 0x0064 && segs[1] == 0xff9b && segs[2] == 1); // 64:ff9b::/96 & 64:ff9b:1::/48
    let is_teredo = seg0 == 0x2001 && segs[1] == 0x0000; // 2001::/32
    let is_benchmark = seg0 == 0x2001 && segs[1] == 0x0002 && segs[2] == 0x0000; // 2001:2::/48
    let is_doc = seg0 == 0x2001 && segs[1] == 0x0db8; // 2001:db8::/32
    let is_discard = seg0 == 0x0100 && segs[1] == 0 && segs[2] == 0 && segs[3] == 0; // 100::/64

    v6.is_loopback()
        || v6.is_unspecified()
        || v6.is_multicast()
        || is_unique_local
        || is_unicast_link_local
        || is_site_local_deprecated
        || is_nat64
        || is_teredo
        || is_benchmark
        || is_doc
        || is_discard
}

fn has_raw_authority_confusion(raw_url: &str) -> bool {
    let trimmed = raw_url.trim();
    if trimmed.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return true;
    }
    if let Some(after_scheme) = trimmed.split_once("://").map(|(_, rest)| rest) {
        let authority_end = after_scheme
            .find(['/', '?', '#'])
            .unwrap_or(after_scheme.len());
        let authority = &after_scheme[..authority_end];
        if authority.contains('\\') || authority.contains('@') || authority.contains('%') {
            return true;
        }
    }
    false
}

fn is_obfuscated_numeric_host(host: &str) -> bool {
    if host.starts_with("0x") || host.parse::<u32>().is_ok() {
        return true;
    }
    if host.parse::<Ipv4Addr>().is_ok() {
        return false;
    }
    // Block shorthand/octal/hex dotted IPv4 forms (e.g. `127.1`, `0177.0.0.1`, `0x7f.1`).
    let parts: Vec<&str> = host.split('.').collect();
    if parts.len() >= 2 && parts.len() <= 4 {
        let all_numeric_tokens = parts.iter().all(|seg| {
            !seg.is_empty()
                && (seg.starts_with("0x")
                    || (seg.len() > 1 && seg.starts_with('0') && seg.chars().all(|c| c.is_ascii_digit()))
                    || seg.chars().all(|c| c.is_ascii_digit()))
        });
        if all_numeric_tokens {
            return true;
        }
    }
    false
}

pub fn is_forbidden_hostname(host: &str) -> bool {
    let lower = host
        .trim()
        .trim_start_matches('[')
        .trim_end_matches(']')
        .trim_end_matches('.')
        .to_ascii_lowercase();
    if lower.is_empty()
        || lower == "localhost"
        || lower.ends_with(".localhost")
        || lower.ends_with(".local")
        || lower.ends_with(".internal")
        || lower.ends_with(".localdomain")
        || lower.ends_with(".home.arpa")
        || lower.ends_with(".intranet")
        || lower.ends_with(".corp")
        || lower.ends_with(".lan")
        || lower == "metadata.goog"
        || lower == "metadata"
    {
        return true;
    }
    !lower.contains('.') && lower.parse::<IpAddr>().is_err()
}

/// Validates scheme, absence of embedded credentials, host safety, allowed port, and rejects
/// numeric/obfuscated/encoded hosts prior to DNS resolution.
pub fn validate_url_syntax(raw_url: &str) -> Result<(Url, String, u16), String> {
    if has_raw_authority_confusion(raw_url) {
        return Err(
            "SECURITY_VIOLATION: URL authority contains forbidden characters (`\\`, `@`, `%`, whitespace)".to_string(),
        );
    }
    let parsed = Url::parse(raw_url.trim()).map_err(|e| format!("Invalid URL syntax: {e}"))?;

    let scheme = parsed.scheme();
    if scheme != "http" && scheme != "https" {
        return Err(format!(
            "SECURITY_VIOLATION: unsupported URL scheme `{scheme}`; only http/https allowed"
        ));
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err("SECURITY_VIOLATION: URLs with embedded credentials are blocked".to_string());
    }

    let raw_host = parsed
        .host_str()
        .ok_or_else(|| "SECURITY_VIOLATION: URL missing host".to_string())?;
    if raw_host.contains('%') {
        return Err("SECURITY_VIOLATION: percent-encoded or zoned hosts are blocked".to_string());
    }
    let host = raw_host
        .trim_start_matches('[')
        .trim_end_matches(']')
        .trim_end_matches('.')
        .to_ascii_lowercase();

    if is_forbidden_hostname(&host) {
        return Err(format!(
            "SECURITY_VIOLATION: local/internal hostname `{host}` blocked by SSRF guard"
        ));
    }

    if is_obfuscated_numeric_host(&host) {
        return Err(format!(
            "SECURITY_VIOLATION: obfuscated numeric host `{host}` blocked by SSRF guard"
        ));
    }

    if let Ok(ip) = host.parse::<IpAddr>() {
        if is_forbidden_ip(ip) {
            return Err(format!(
                "SECURITY_VIOLATION: internal/reserved IP `{ip}` blocked by SSRF guard"
            ));
        }
    }

    let port = parsed
        .port_or_known_default()
        .ok_or_else(|| "Unable to determine target port".to_string())?;
    if !ALLOWED_REMOTE_PORTS.contains(&port) {
        return Err(format!(
            "SECURITY_VIOLATION: disallowed target port `{port}` blocked by SSRF guard"
        ));
    }

    Ok((parsed, host, port))
}

/// Resolves DNS asynchronously and fails closed unless at least one valid public IP is found and
/// ALL returned addresses are public/non-reserved.
pub async fn validate_and_resolve_remote_url(raw_url: &str) -> Result<ValidatedRemoteUrl, String> {
    let (parsed, host, port) = validate_url_syntax(raw_url)?;

    let addrs: Vec<SocketAddr> = tokio::net::lookup_host((host.as_str(), port))
        .await
        .map_err(|e| {
            format!(
                "SECURITY_VIOLATION: SSRF DNS resolution failed (fail-closed) for `{host}`: {e}"
            )
        })?
        .collect();

    if addrs.is_empty() {
        return Err(format!(
            "SECURITY_VIOLATION: SSRF DNS returned zero addresses (fail-closed) for `{host}`"
        ));
    }

    for addr in &addrs {
        if is_forbidden_ip(addr.ip()) {
            return Err(format!(
                "SECURITY_VIOLATION: hostname `{host}` resolved to forbidden IP {}",
                addr.ip()
            ));
        }
    }

    Ok(ValidatedRemoteUrl {
        normalized_url: parsed.to_string(),
        host,
        port,
        resolved_addrs: addrs,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ssrf_guard_blocks_private_cgnat_metadata_obfuscated_and_ipv4_mapped_ips() {
        for forbidden_ip in [
            "127.0.0.1",
            "10.0.0.5",
            "172.16.4.2",
            "192.168.1.10",
            "169.254.169.254",
            "100.64.12.34",
            "0.0.0.0",
            "::1",
            "fe80::1",
            "fc00::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "fec0::1",
            "64:ff9b::127.0.0.1",
            "2001::1",
            "2001:db8::1",
            "100::1",
        ] {
            let ip: IpAddr = forbidden_ip.parse().unwrap();
            assert!(
                is_forbidden_ip(ip),
                "expected is_forbidden_ip({forbidden_ip}) == true"
            );
        }

        let public_ip: IpAddr = "93.184.216.34".parse().unwrap();
        assert!(!is_forbidden_ip(public_ip));

        for bad_url in [
            "file:///C:/Windows/win.ini",
            "gopher://127.0.0.1:6379/_INFO",
            "ftp://example.com/file",
            "http://127.0.0.1:8000/secret",
            "http://localhost/healthz",
            "http://localhost./healthz",
            "http://sub.localhost/admin",
            "http://127.1/secret",
            "http://0177.0.0.1/secret",
            "http://0x7f.0.0.1/secret",
            "http://[::ffff:127.0.0.1]/admin",
            "http://[::ffff:7f00:1]/admin",
            "http://[fe80::1%25eth0]/",
            "http://[fec0::1]/",
            "http://[64:ff9b::127.0.0.1]/",
            "http://100.64.0.1/internal",
            "http://2130706433/secret",
            "http://0x7f000001/secret",
            "https://user:pass@example.com/video.mp4",
            "https://api.github.com@127.0.0.1/",
            "http://api.github.com\\@127.0.0.1/",
            "http://%31%32%37.0.0.1/",
            "https://93.184.216.34:22/",
            "http://93.184.216.34:6379/",
            "http://1.1.1.1:11434/api/tags",
            "http://nas.local/video.mp4",
            "http://myhost.localdomain/",
            "http://intranet.internal/",
            "http://redis/keys",
        ] {
            assert!(
                validate_url_syntax(bad_url).is_err(),
                "expected validate_url_syntax to reject {bad_url:?}"
            );
        }

        for good_url in [
            "https://api.github.com/zen",
            "http://93.184.216.34/index.html",
            "https://93.184.216.34:8443/hook",
        ] {
            assert!(
                validate_url_syntax(good_url).is_ok(),
                "expected validate_url_syntax to accept {good_url:?}"
            );
        }
    }

    #[tokio::test]
    async fn ssrf_resolver_fails_closed_when_dns_cannot_resolve() {
        let err =
            validate_and_resolve_remote_url("https://nonexistent.invalid.jarvis.test/video.mp4")
                .await
                .expect_err("unresolved DNS must fail closed");
        assert!(err.contains("SECURITY_VIOLATION"));
    }
}
