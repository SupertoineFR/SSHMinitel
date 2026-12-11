# CLAUDE.md

Minitel 2 → V.23 modem over SIP → interactive SSH shell on any Linux host.
This is a dial-in shell gateway, not a BBS. User-facing documentation is in README.md.

## Chain

```
Minitel 2 ─ PAP2T (ext 502) ─ FreePBX 192.168.1.150 ─ SIP ext 504
  ─ modem-bridge (minitel-modem.exe, Rust, BinModem crates) ─ TCP 127.0.0.1:2323
  ─ gateway (Python, paramiko) ─ SSH ─ remote host
```

- `modem-bridge/`: a SIP line plus a BinModem `Modem`. It answers on "ATA to answer". In Data state it relays raw bytes to the gateway's TCP port.
  - `plc.rs`: packet-loss concealment (fills holes of exact zeros, up to 200 ms).
  - `wav.rs`: writes call recordings.
  - `bin/fake-minitel.rs`: a software caller for tests.
  - `bin/replay-call.rs`: replays a recorded WAV through a fresh modem offline.
  - Licence: GPL-3.0-or-later, because it links BinModem's GPL crates. The rest of the project is PolyForm Noncommercial.
- `gateway/minitel_gateway/`:
  - `link.py`: parity and pacing.
  - `keys.py`: Minitel key decoding.
  - `termfilter.py`: translates output for the Minitel.
  - `ui.py`: mode switch and form input.
  - `hostkeys.py`: known_hosts.
  - `session.py`: login flow, SSH, shell.
  - `server.py`: TCP listener.
  - `__main__.py`: entry point.
- `config/gateway.toml`: all settings. Relative paths in it resolve from the config file's own folder.
- `scripts/{install,start,stop}.ps1`, plus `start.bat` and `stop.bat`. `start.ps1 -Account freepbx504 -Record`. PIDs go in `run/`.

## Hard rules from the user

- **Never edit `BinModem/`.** It is git-ignored and only linked by path. Work around its behaviour in modem-bridge.
  - Target BinModem's implementation only; compatibility with other softmodems is secondary.
  - Do not invent BinModem command-line options. Read its source.
- **Never modify the remote Linux host, and never assume root.** It must work with any Linux shell. The only thing run remotely is the fixed `TERM` probe.
- **FreePBX needs no changes.** If its config must be checked, use a Chrome subagent and the user logs in.
- **Leave the PAP2T configuration alone** unless a demonstrated problem requires a change, and then only with the user's approval.
- **Passwords never go in logs, files, process arguments or command lines.** fake-minitel uses `@env:NAME` for this.
- **Host keys are never verified silently.**
  - For an unknown key, show OpenSSH's prompt: "The authenticity of host ...", "ED25519 key fingerprint is SHA256:...", "This key is not known by any other names.", and "(yes/no/once/[fingerprint])?".
  - A changed key is always refused.
- **Don't claim something works until it has been tested.** Say what was tested and how.
- **Commit only when asked.**

## Lab

- **Minitel:** ext 502 dials 504.
- **SIP accounts:** `[freepbx504]` (the bridge) and `[freepbx505]` (the test caller), in `%APPDATA%\BinModem\sip.txt`.
- **Test host:** 192.168.1.144, user `user`.
  - Pass the password through the environment, never in arguments. Throwaway machine; the user said not to question the password.
  - It has the `minitel2-80` terminfo entry (Debian package `ncurses-term`).
- **Network:** the PAP2T sits behind an OpenWrt Wi-Fi bridge on congested 2.4 GHz.
  - This causes packet loss and jitter: white parity-error blocks on screen, and occasional dropped calls.
  - The PC is wired.
- **A real Minitel call may be live.** Before restarting the bridge or gateway, check that the last `sip:` line in `logs/bridge.log` says `call=idle`. Restarting once cut off the user's call.

## Build and test

```powershell
cargo build --release --manifest-path modem-bridge/Cargo.toml
.venv\Scripts\python -m pytest gateway/tests/test_units.py
# Integration test: needs MINITEL_TEST_HOST, MINITEL_TEST_USER, MINITEL_TEST_PASSWORD; uses port 2399
.venv\Scripts\python gateway/tests/integration_test.py
# Run the gateway on its own
$env:PYTHONPATH="gateway"; .venv\Scripts\python -m minitel_gateway --config config/gateway.toml [--check]
```

- **Full-chain test without the Minitel:** `fake-minitel.exe` calls 504 from account 505.
  - Use `--send` steps: text, `@wait:s`, `@expect:text`, `@env:NAME`.
  - Exit code 0 means it connected and every expect matched.
- **Offline diagnosis:** `replay-call.exe logs\calls\call-*.wav [--plc]`.
- Piping `start.ps1`'s stdout makes the call hang, because the children inherit the handles. Launch it with `Start-Process` and redirected output instead.
- Python lives in `.venv` (paramiko). Use `python -I` for scratch analysis scripts.

## Minitel facts that cost time

- **Framing:** 7E1. BinModem passes the parity bit through, so the gateway strips it on input and adds even parity on output.
- **Téléinformatique mode:**
  - Enter with `ESC : 1 }`; the Minitel acknowledges with `CSI ? z`. Leave with `CSI ? {`.
  - After entering, send `ESC [ 12 h` (local echo off), then `ESC ( B` + SI.
  - Without `ESC ( B` + SI the Minitel stays on the French character set, and `@ [ \ ] { | } ~` show as accents. Fnct+T A does the same by hand.
- **Keys in téléinformatique mode:**
  - Correction = `ESC O l`, Envoi = `ESC O M`, Annulation = `ESC O Q`, Répétition = `ESC O S`.
  - Ctrl+← = DEL; the arrows send `ESC [ A–D`.
  - In Vidéotex mode the same keys arrive as SEP (0x13) + a letter.
- **Screen:** 80×24, no scroll region. Cursor hide/show are `ESC [ < 1 h` / `ESC [ < 1 l`.
  - `termfilter.py` passes only what the Minitel supports and transliterates to ASCII.
- **`TERM` order:** `minitel2-80`, `minitel1b-80`, `vt100`, picked by the remote probe. The shell also gets `LC_ALL=C`.
- Manual: `Mode-demploi-Minitel-2-philips.pdf`.

## BinModem behaviour that shapes the bridge

- **No carrier-loss tolerance.** The call ends the moment the V.23 pump loses carrier. That happens when the envelope drops below 0.5 × its peak, or when the discriminator spread is ≥ 0.6.
  - A single lost RTP packet (20 ms of zeros from the jitter buffer) used to drop the call.
  - Hence `plc.rs`: it fills holes only while the line is live, with the pitch period from 3 ms before the hole (skipping the resampler's fade ramp).
  - Disable it with `--no-plc`.
- **`queued()` is about 0** without error control, so it is useless as backpressure. The bridge keeps its own `outq` (bounded by `--room`) and feeds bytes from the per-sample loop.
- **`--extra-stop-bits N`** (default 1) spaces bytes at `(10+N)` bit-times so the Minitel can resync after a line glitch.
  - Verified from a recording: 11.0 bits from one character's start to the next.
  - The gateway paces at 105 cps to match (`[line] chars_per_second`).
- **Settings:** init is `AT+MS=V23C,0` (automode off) and `ATS2=255` (no `+++` escape). The bridge answers 1000 ms after the ring (`--answer-after`).
- **Recordings** (`--record` / `-Record`) are stereo WAV: left = heard, right = sent. About 17 MB for 4.5 minutes.
- **Decoding a recording yourself:** the FM discriminator needs at least two cascaded boxcar filters. A single boxcar lets the mixing image through and invents characters out of idle mark.

## Status (2026-12-11)

- **Working on the real Minitel:** login form, host-key prompt, shell, fast typing, correct character set.
- **Remaining:** downstream white blocks, caused by the Wi-Fi bridge.
  - The extra stop bit was added; the user has not retested fastfetch and nano with it yet.
- **Not yet tried on the Minitel:** full-screen programs (`nano`, `less`, `vim`) beyond a quick look at nano.
- **Not committed yet:** everything after the initial commit.
