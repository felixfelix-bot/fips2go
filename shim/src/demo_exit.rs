//! Controlled, no-payment phone exit experiment. Not a general exit service.
use std::net::{Ipv6Addr, SocketAddrV4};

#[derive(Clone, Debug, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub peer: Ipv6Addr,
    pub destination: SocketAddrV4,
    pub byte_cap: u64,
}
impl Config {
    pub fn validate(&self) -> Result<(), String> {
        if self.peer.octets()[0] != 0xfd
            || self.destination.port() == 0
            || self.destination.ip().is_unspecified()
            || self.destination.ip().is_multicast()
            || self.byte_cap == 0
            || self.byte_cap > 16 * 1024 * 1024
        {
            return Err("demo_exit requires an fd peer, IPv4 unicast destination:port and 1..16777216 byte cap".into());
        }
        Ok(())
    }
}
// Only fed from FIPS app-owned TUN: pinned fips 8b8433a reconstructs
// the outer source from the authenticated session (handlers/session.rs:678).
// Never feed arbitrary TUN or socket packets to this boundary.
struct Policy {
    config: Config,
    ours: Ipv6Addr,
    remaining: u64,
    // One flow as well as one destination bounds stack resource consumption.
    flow: Option<(u8, u16)>,
}
impl Policy {
    fn new(config: Config, ours: Ipv6Addr) -> Self {
        Self {
            remaining: config.byte_cap,
            config,
            ours,
            flow: None,
        }
    }
    fn charge(&mut self, n: usize) -> Option<()> {
        self.remaining = self.remaining.checked_sub(n as u64)?;
        Some(())
    }
    fn ingress(&mut self, outer: &[u8]) -> Option<Vec<u8>> {
        if outer.len() < 40
            || outer[0] >> 4 != 6
            || outer[6] != 4
            || outer[8..24] != self.config.peer.octets()
            || outer[24..40] != self.ours.octets()
            || usize::from(u16::from_be_bytes([outer[4], outer[5]])) + 40 != outer.len()
        {
            return None;
        }
        let inner = &outer[40..];
        let (proto, src, dst) = transport(inner)?;
        if inner[12..16] != crate::exit::inner_ipv4(&self.config.peer.octets()).octets()
            || inner[16..20] != self.config.destination.ip().octets()
            || dst != self.config.destination.port()
            || src == 0
        {
            return None;
        }
        if self.flow.is_some_and(|f| f != (proto, src)) {
            return None;
        }
        self.charge(inner.len())?;
        self.flow = Some((proto, src));
        let mut packet = inner.to_vec();
        crate::exit::clamp_mss(&mut packet, crate::exit::MSS_IPV4);
        Some(packet)
    }
    fn reply(&mut self, inner: &[u8]) -> Option<Vec<u8>> {
        let (proto, src, dst) = transport(inner)?;
        if self.flow != Some((proto, dst))
            || src != self.config.destination.port()
            || inner[12..16] != self.config.destination.ip().octets()
            || inner[16..20] != crate::exit::inner_ipv4(&self.config.peer.octets()).octets()
        {
            return None;
        }
        self.charge(inner.len())?;
        let mut packet = inner.to_vec();
        crate::exit::clamp_mss(&mut packet, crate::exit::MSS_IPV4);
        Some(crate::exit::wrap(
            &packet,
            &self.ours.octets(),
            &self.config.peer.octets(),
        ))
    }
}
// Deliberately no options, fragments, ICMP, IPv6 or extension headers.
fn transport(p: &[u8]) -> Option<(u8, u16, u16)> {
    if p.len() < 28
        || p.len() > 1240
        || p[0] != 0x45
        || usize::from(u16::from_be_bytes([p[2], p[3]])) != p.len()
        || u16::from_be_bytes([p[6], p[7]]) & !0x4000 != 0
    {
        return None;
    }
    match p[9] {
        17 if usize::from(u16::from_be_bytes([p[24], p[25]])) == p.len() - 20 => {}
        6 if p.len() >= 40 && p[32] >> 4 >= 5 && usize::from(p[32] >> 4) * 4 <= p.len() - 20 => {}
        _ => return None,
    }
    Some((
        p[9],
        u16::from_be_bytes([p[20], p[21]]),
        u16::from_be_bytes([p[22], p[23]]),
    ))
}

/// Separate stack: remote traffic can never share the phone's local flows.
pub struct DemoExit {
    policy: std::sync::Arc<std::sync::Mutex<Policy>>,
    input: tokio::sync::mpsc::Sender<Vec<u8>>,
    _forwarder: crate::forward::Forwarder,
}
impl DemoExit {
    pub fn spawn(
        config: Config,
        ours: Ipv6Addr,
        mesh: tokio::sync::mpsc::Sender<Vec<u8>>,
        protect: Option<crate::SocketProtect>,
        running: std::sync::Arc<std::sync::atomic::AtomicBool>,
    ) -> std::io::Result<Self> {
        config
            .validate()
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidInput, e))?;
        let policy = std::sync::Arc::new(std::sync::Mutex::new(Policy::new(config, ours)));
        let (input, rx) = tokio::sync::mpsc::channel(32);
        let (tx, replies) = std::sync::mpsc::channel();
        let forwarder =
            crate::forward::Forwarder::spawn(rx, tx, protect, running.clone(), 1240, None)?;
        let p = policy.clone();
        std::thread::Builder::new()
            .name("demo-exit-replies".into())
            .spawn(move || {
                for inner in replies {
                    if !running.load(std::sync::atomic::Ordering::Relaxed) {
                        break;
                    }
                    if let Some(outer) = p.lock().unwrap().reply(&inner) {
                        // Never block the forwarder behind mesh congestion.
                        let _ = mesh.try_send(outer);
                    }
                }
            })?;
        Ok(Self {
            policy,
            input,
            _forwarder: forwarder,
        })
    }
    /// Claim ONLY proto4 from the configured peer. Everything else still
    /// goes through ExitSwitch and the existing inbound client firewall.
    pub fn claim(&self, outer: &[u8]) -> bool {
        let mut p = self.policy.lock().unwrap();
        if outer.len() < 40
            || outer[0] >> 4 != 6
            || outer[6] != 4
            || outer[8..24] != p.config.peer.octets()
        {
            return false;
        }
        match p.ingress(outer) {
            Some(inner) => {
                let _ = self.input.try_send(inner);
            }
            None => tracing::trace!("demo exit rejected packet: policy/format/budget"),
        }
        true
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn policy() -> Policy {
        Policy::new(
            Config {
                peer: "fd01::2".parse().unwrap(),
                destination: "127.0.0.1:8080".parse().unwrap(),
                byte_cap: 4096,
            },
            "fd02::1".parse().unwrap(),
        )
    }
    fn udp(p: &Policy) -> Vec<u8> {
        let mut v = vec![0u8; 29];
        v[0] = 0x45;
        v[2..4].copy_from_slice(&29u16.to_be_bytes());
        v[8] = 64;
        v[9] = 17;
        v[12..16].copy_from_slice(&crate::exit::inner_ipv4(&p.config.peer.octets()).octets());
        v[16..20].copy_from_slice(&p.config.destination.ip().octets());
        v[20..22].copy_from_slice(&12345u16.to_be_bytes());
        v[22..24].copy_from_slice(&8080u16.to_be_bytes());
        v[24..26].copy_from_slice(&9u16.to_be_bytes());
        v[28] = 42;
        v
    }
    #[test]
    fn authenticated_ingress_and_reply_budget() {
        let mut p = policy();
        let inner = udp(&p);
        let outer = crate::exit::wrap(&inner, &p.config.peer.octets(), &p.ours.octets());
        assert_eq!(p.ingress(&outer), Some(inner.clone()));
        let mut reply = inner.clone();
        reply[12..16].copy_from_slice(&inner[16..20]);
        reply[16..20].copy_from_slice(&inner[12..16]);
        reply[20..22].copy_from_slice(&inner[22..24]);
        reply[22..24].copy_from_slice(&inner[20..22]);
        assert_eq!(
            p.reply(&reply),
            Some(crate::exit::wrap(
                &reply,
                &p.ours.octets(),
                &p.config.peer.octets()
            ))
        );
        let mut spoof = outer.clone();
        spoof[8] ^= 1;
        assert!(p.ingress(&spoof).is_none());
        spoof = outer.clone();
        spoof[52] ^= 1;
        assert!(p.ingress(&spoof).is_none());
        spoof = outer.clone();
        spoof[63] ^= 1;
        assert!(p.ingress(&spoof).is_none());
        spoof = outer.clone();
        spoof[46] = 0x20;
        assert!(p.ingress(&spoof).is_none());
        p.remaining = 28;
        assert!(p.ingress(&outer).is_none());
        assert!(p.reply(&reply).is_none());
    }
    #[test]
    fn protected_udp_forwarder_returns_over_mesh() {
        use std::sync::{
            Arc,
            atomic::{AtomicBool, AtomicUsize, Ordering},
        };
        let server = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        server
            .set_read_timeout(Some(std::time::Duration::from_secs(3)))
            .unwrap();
        let mut p = policy();
        p.config.destination = match server.local_addr().unwrap() {
            std::net::SocketAddr::V4(a) => a,
            _ => unreachable!(),
        };
        let mut inner = udp(&p);
        inner[22..24].copy_from_slice(&p.config.destination.port().to_be_bytes());
        let (mesh, mut replies) = tokio::sync::mpsc::channel(16);
        let running = Arc::new(AtomicBool::new(true));
        let protected = Arc::new(AtomicUsize::new(0));
        let count = protected.clone();
        let demo = DemoExit::spawn(
            p.config.clone(),
            p.ours,
            mesh,
            Some(Arc::new(move |_| {
                count.fetch_add(1, Ordering::SeqCst);
            })),
            running.clone(),
        )
        .unwrap();
        assert!(demo.claim(&crate::exit::wrap(
            &inner,
            &p.config.peer.octets(),
            &p.ours.octets()
        )));
        let mut buf = [0; 32];
        let (n, from) = server.recv_from(&mut buf).unwrap();
        assert_eq!(&buf[..n], &[42]);
        server.send_to(b"OK", from).unwrap();
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        let reply = rt.block_on(async {
            tokio::time::timeout(std::time::Duration::from_secs(3), replies.recv())
                .await
                .unwrap()
                .unwrap()
        });
        assert_eq!(&reply[8..24], &p.ours.octets());
        assert_eq!(&reply[24..40], &p.config.peer.octets());
        assert_eq!(&reply[68..], b"OK");
        assert_eq!(protected.load(Ordering::SeqCst), 1);
        running.store(false, Ordering::Relaxed);
        drop(demo);
    }
    #[test]
    fn disabled_by_default_and_unsupported_fail_closed() {
        assert!(
            crate::config::ShimConfig::from_json(r#"{"nsec":""}"#)
                .unwrap()
                .demo_exit
                .is_none()
        );
        assert!(crate::config::ShimConfig::from_json(r#"{"nsec":"","demo_exit":{"peer":"fd01::2","destination":"127.0.0.1:8080","byte_cap":0}}"#).is_err());
        let mut p = policy();
        let inner = udp(&p);
        assert!(p.reply(&inner).is_none());
        for (index, value) in [
            (0, 0x46),
            (9, 1),
            (9, 41),
            (6, 0x20),
            (7, 1),
            (24, 0xff),
            (2, 0xff),
        ] {
            let mut bad = inner.clone();
            bad[index] = value;
            assert!(
                p.ingress(&crate::exit::wrap(
                    &bad,
                    &p.config.peer.octets(),
                    &p.ours.octets()
                ))
                .is_none()
            );
        }
        for len in 0..inner.len() {
            assert!(transport(&inner[..len]).is_none());
        }
        let outer = crate::exit::wrap(&inner, &p.config.peer.octets(), &p.ours.octets());
        assert!(p.ingress(&outer).is_some());
        let mut second = outer.clone();
        second[61] ^= 1;
        assert!(p.ingress(&second).is_none());
        assert_eq!(p.remaining, 4096 - inner.len() as u64);
    }
    #[test]
    fn explicit_policy_required() {
        let c: Config = serde_json::from_str(
            r#"{"peer":"fd00::2","destination":"192.0.2.1:8080","byte_cap":4096}"#,
        )
        .unwrap();
        assert!(c.validate().is_ok());
        let mut bad = c.clone();
        bad.byte_cap = 0;
        assert!(bad.validate().is_err());
    }
}
