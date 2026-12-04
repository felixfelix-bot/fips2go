# Phone-as-exit controlled demo (not a production exit)

Disabled unless `demo_exit` is supplied to the Rust config. Debug Android builds read
an app-private `files/demo-exit.json` on VPN startup. Release Android builds ignore
that file. Stop/restart the VPN after any change. No payment, advert or discovery
service is added.

Example file (replace both addresses with the authenticated client's FIPS IPv6
address and your controlled IPv4 server endpoint):

```json
{"peer":"fd01::2","destination":"192.0.2.10:8080","byte_cap":1048576}
```

Install the debug APK, launch once, stop VPN, then from the host:

```sh
adb shell run-as org.fips.android sh -c 'mkdir -p files'
adb shell run-as org.fips.android sh -c 'cat > files/demo-exit.json' < demo-exit.json
```

Start VPN in the app. Disable by stopping VPN and deleting the file:
`adb shell run-as org.fips.android rm files/demo-exit.json`.
The destination may deliberately be a controlled LAN endpoint; do not use an
untrusted server. Client selects this phone as its exit using existing client
configuration and opens only the configured destination. Avoid DNS, ICMP and
other preliminary requests; use a literal IPv4 address. The first accepted
TCP/UDP source port/protocol is pinned for the whole engine lifetime: restart to
run another flow or reset the budget.

## Boundary and path

Pinned FIPS `8b8433a`, `src/node/handlers/session.rs:675-695`, reconstructs
outer IPv6 source from the decrypted/authenticated FSP session's node address,
not the inner payload. The pump consumes that app-owned-TUN receiver only.
Demo ingress requires that source to equal the explicit peer, the outer target
to equal this phone, and IPv4 source to equal `exit::inner_ipv4(peer)`. It validates
exact lengths, destination address AND port, and TCP/UDP headers. No options,
fragments, ICMP, IPv6 encapsulation or packets above inner MTU 1240 are accepted.
The existing client `ExitSwitch` and mesh inbound firewall are not weakened.

Accepted packets enter a separate instance of the existing `Forwarder`, which
uses `ipstack` and the engine's VPN socket-protect hook. Replies are validated
against the sole flow, wrapped with phone/client FIPS addresses and queued on
the node's mesh outbound channel, never on the phone's local TUN writer.

## Limits and honest scope

* Aggregate inner-IP bytes admitted in both directions <= explicit budget,
  max 16 MiB per engine start. Dropped congested packets remain charged.
* This bounds **mesh forwarding**, not raw cellular/socket billing: TCP/IP
  overhead, retransmissions and data already buffered by the existing forwarder
  are not metered. No paid-service accounting claim.
* One peer, one destination:port, one flow; ingress queue 32 packets. The existing
  forwarder has an unbounded reply channel and socket buffers; this is a controlled
  demo, not hardened multi-tenant resource isolation.
* Socket protect callback is the existing fire-and-forget API; it cannot report
  Android `protect()` failure. Physical device validation remains required.
* Budget is memory-only and resets on VPN restart. No persistence/payment/lease.
* Unit integration exercises real protected-hook UDP socket forwarding and mesh
  reply wrapping. It does not by itself prove a phone/remote-client Internet path.

## Verification

`CARGO_BUILD_JOBS=2 cargo test --manifest-path shim/Cargo.toml --lib demo_exit::tests`

Full host suite: `CARGO_BUILD_JOBS=2 cargo test --manifest-path shim/Cargo.toml --lib -- --test-threads=1`.
On the development host the existing `exit::tests::fips_carries_ipv4_in_ipv6_between_nodes`
is blocked by the machine's FIPS peer denylist; do not change host ACLs to hide that.
Remaining demo: rebuild native x86_64/arm64 library, assemble debug APK, install,
configure the file, connect authenticated remote client and show controlled UDP/TCP
request/reply plus denial of wrong peer/source/destination and exhausted budget.
