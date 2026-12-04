# Exfiltration tripwire receipt

Opt-in canary bait and an outbound-connection ledger for one approved run.
The signed receipt attests whether bait was planted, whether bait was read,
whether a bait marker was seen leaving on watched channels, and which hosts
the local proxy observed versus `tripwire.allowed_hosts`.

## What it is

When a contract sets `tripwire.enabled` (or includes a `tripwire` object),
RunSpecimen:

1. Requires opt-in isolation (`sandbox-exec` or `bwrap`). Backend `none`,
   `docker`, `podman`, and `microvm` fail closed (container/VM backends do not
   inject the proxy into the workload netns, so the ledger would be empty).
2. Plants unique, harmless FAKE credentials in the workspace before spawn:
   a fake `.env`, an AWS profile stub under `.aws/credentials`, and an SSH key
   stub under `.ssh/id_rsa.runspecimen-canary` (kinds are selectable).
   Each value embeds a marker tied to the run ID.
3. When `isolation.network` is true, starts a small loopback HTTP/CONNECT proxy,
   injects `HTTP(S)_PROXY` into the job environment, and records every outbound
   host the proxy sees. **Forwarding is CONNECT-only:** plain HTTP methods are
   ledgered then answered `501` (absolute-form forward is not implemented).
   Workloads that need plain HTTP through the proxy will break when
   `HTTP_PROXY` is injected; use HTTPS/CONNECT or keep `isolation.network`
   false. On macOS `sandbox-exec`, the seatbelt profile allows network only to
   that proxy peer.
4. After the run, records bait reads (atime best-effort and/or marker in
   captures/outputs), scans stdout/stderr/required outputs for markers
   (including base64 and URL encodings), removes the bait files so
   `source_unchanged` stays honest, and binds a `tripwire` object into the
   receipt.

## Contract shape

```json
{
  "isolation": { "backend": "bwrap", "network": false },
  "tripwire": {
    "enabled": true,
    "allowed_hosts": [],
    "bait": ["env", "aws_profile", "ssh_key"]
  }
}
```

Rules:

- `tripwire` is optional. Absent means disabled.
- `enabled` defaults to true when the object is present.
- `bait` defaults to all three kinds. Unknown kinds fail closed.
- `allowed_hosts` is a list of hostnames (no ports, no URLs). Required empty
  when `isolation.network` is false. When network is true, the proxy ledger
  compares contacted hosts to this allow-list.
- Existing bait paths are never overwritten; the run fails closed instead.
- Holder `execution_approval` policies cannot combine with tripwire.

## Receipt field

Additive optional `tripwire` on `certificate.json` (bound into
`certificate_id` when present). Typical keys:

| Field | Meaning |
| --- | --- |
| `bait_planted` | Bait files were planted for this run |
| `bait_read` | At least one bait showed a read signal |
| `bait_seen_leaving` | A marker appeared in captures or required outputs |
| `contacted_hosts` / `allowed_hosts` / `disallowed_hosts` | Proxy ledger vs allow-list (when proxy used) |
| `hosts_within_allowlist` | Contacted hosts ⊆ allow-list (false on ledger integrity failure) |
| `ledger_error` | Present when the proxy ledger is missing/empty/malformed; cert stays issued with `clean=false` |
| `clean` | No marker seen leaving, hosts within allow-list, and no `ledger_error` |
| `claim` / `residual` | Honest scope text |

When the proxy starts it writes a `ledger_start` header. A present-but-empty
(or zero-byte) ledger is therefore an integrity failure, not “no traffic”.
No-traffic after a successful proxy start is a ledger that contains only the
start header (and yields `hosts_within_allowlist=true` when the allow-list
check runs). Ledger failures mark the certificate not clean; they do not refuse
certificate issuance (same posture as `bait_seen_leaving`).

Historical receipts omit `tripwire`. Do not rewrite an issued certificate to
add it.

## Honest limits

A clean tripwire only means bait was not observed on the watched channels and
(when a ledger was kept) contacted hosts stayed within `allowed_hosts`. It does
**not** prove that nothing leaked.

Out of scope:

- Covert channels (timing, DNS tunneling outside the proxy, steganography)
- Real secrets that already lived outside the planted bait
- Traffic that never traverses the proxy

Platform notes:

- **macOS `sandbox-exec`:** the ledger only sees traffic through the proxy.
  Tools that ignore proxy settings are **blocked** by the seatbelt peer rule,
  not logged. Apple has deprecated `sandbox-exec` (long-term platform risk).
- **Linux `bwrap` with `network: true`:** proxy env is injected; non-proxy
  egress is **not** blocked. The ledger records proxied hosts only.
- The proxy does **not** decrypt HTTPS. Domain fronting / SNI tricks against
  the CONNECT target remain possible.
- Plain HTTP through the proxy is **not** forwarded (CONNECT-only). Injecting
  `HTTP_PROXY` can break plain-HTTP clients; those requests are recorded then
  rejected with `501`.
- Bait read via atime is best-effort and may be silent on `noatime` mounts;
  marker-in-output remains the stronger signal.

## Events

Hash-chained event types (when tripwire is enabled):

- `tripwire_bait_planted`
- `tripwire_proxy_started` (network allowed)
- `tripwire_bait_read`
- `tripwire_bait_seen_leaving`
- `tripwire_hosts_ledger`
- `tripwire_attestation`

## Related

- [SCHEMA_COMPATIBILITY.md](SCHEMA_COMPATIBILITY.md) — optional receipt fields
- [THREAT_MODEL.md](THREAT_MODEL.md) — isolation residual
- [USER_GUIDE.md](USER_GUIDE.md) — contract fields
