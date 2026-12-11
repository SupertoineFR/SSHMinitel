# SSHMinitel
Use a minitel and VOIP ATA to get a linux shell over a phone line  
This project requires the use of [BinModem](https://github.com/CasualArclamp/BinModem) 

Pick up a French Minitel 2, dial an extension, and log in to any Linux machine
over SSH:

```text
MINITEL LINUX GATEWAY
=====================

Remote IP: 192.168.1.144
Username: user
Password: *

Connecting...

Connected.

user@debian:~$
```

## How it works

```text
Minitel 2 ──phone line── Linksys PAP2T ──SIP── FreePBX ──SIP/RTP──┐
                                                                   │  Windows PC
                     minitel-modem.exe  (BinModem's modem + SIP, V.23 1200/75)
                                   │  TCP 127.0.0.1:2323, one connection per call
                     Python gateway  (login form, SSH client, terminal translation)
                                   │  SSH
                     any Linux host ── PTY ── shell
```

| Part | What it does |
|---|---|
| [`modem-bridge/`](modem-bridge/) | `minitel-modem.exe`: registers a SIP account, answers each call with BinModem's softmodem in V.23 (sends 1200 bit/s, receives 75 bit/s, as a Minitel expects), and puts the call's byte stream through to the gateway over TCP. Built from BinModem's own `modem` and `sip` crates, **unmodified**. Also fills lost RTP packets (see below). |
| [`gateway/`](gateway/) | The Python gateway: the login screen, input checks, the SSH session (paramiko) with host-key checking, and the translation between Linux output and what a Minitel can show. |
| [`config/gateway.toml`](config/gateway.toml) | All the gateway's settings, commented. |
| [`scripts/`](scripts/) | `install.ps1`, `start.ps1`, `stop.ps1` (and `start.bat` / `stop.bat`). |
| [`tools/`](tools/) | `sim_minitel.py` (a simulated Minitel for testing without a call) and `echo_service.py` (a line test). |

The bridge and the gateway only share a TCP socket. Any softmodem that can put
an answered call through to a TCP port can stand in for the bridge; set
`[line] telnet = true` if it connects as a telnet client, as
`binmodem --answer --bbs` does on a sound card.

## Requirements

- Windows 10/11, Python 3.11 or later, Rust (`cargo`).
- BinModem checked out in `.\BinModem` (it is git-ignored here):
  `git clone https://github.com/CasualArclamp/BinModem`. Tested with 6.4.2.
- A SIP account for the modem in BinModem's account file,
  `%APPDATA%\BinModem\sip.txt` (`binmodem --accounts` lists them). This setup
  uses `[freepbx504]`, extension 504.
- FreePBX and the PAP2T as they are: **no PBX changes are needed.** The
  Minitel's ATA port (extension 502 here) dials 504 like any extension, and
  the call is G.711 µ-law end to end.

## Install

```powershell
.\scripts\install.ps1
```

It creates `.venv` with paramiko, builds `minitel-modem.exe`, and checks the
config.

## Start and stop

```powershell
.\scripts\start.ps1               # or double-click start.bat
.\scripts\start.ps1 -Record       # also record every call to logs\calls\*.wav
.\scripts\start.ps1 -Account freepbx505
.\scripts\stop.ps1                # or stop.bat
```

`start.ps1` starts the gateway, then the bridge, and waits until the SIP
account is registered. Only one program may be registered on the account:
close a BinModem window that uses the same one.

Logs are in `logs\`: `gateway.log` (logins, host keys, sessions; never
passwords or keystrokes) and `bridge.log` (SIP, modem phases, call ends).

## Using it from the Minitel

1. Dial the modem's extension (504), or lift the handset and dial it.
2. When you hear the modem's tone, press **Connexion/Fin**. The screen
   switches to 80 columns by itself.
3. Enter the IP address, the user name and the password. The password is
   shown as `*`.
4. The first time you connect to a host, its key fingerprint is shown and you
   are asked, as `ssh` asks:
   `Are you sure you want to continue connecting (yes/no/once/[fingerprint])?`
   `yes` remembers it, `once` trusts it for this call only, `no` gives up. You
   can also type the fingerprint itself.
5. Leave with `exit` or Ctrl-D, or press **Connexion/Fin** to hang up.

Keys:

| Minitel key | In the login form | In the shell |
|---|---|---|
| Correction, Ctrl+←, ← | erase the last character | erase (DEL) |
| Annulation | clear the field | Ctrl-U (clear the line) |
| Envoi, ↵ | next field | Enter |
| Répétition | | Ctrl-L (redraw) |
| Ctrl+C, Ctrl+D... | | sent as is |
| ↑ ↓ → ← | | arrow keys (history, cursor) |

More mappings can be added in `[keys.map]` in the config.

## The terminal

The Minitel 2 has two standards. The gateway uses the **téléinformatique**
one: 80×24, ASCII, ISO 6429 control sequences. It sends `ESC : 1 }` when the
call connects, turns local echo off (`ESC [ 12 h`), and sends `ESC [ ? {` to
return the Minitel to Vidéotex when the call ends. By hand it is Fnct+T A.

- **Characters** are 7 data bits with even parity. BinModem passes the parity
  bit through, so the gateway strips it on input and adds it on output.
- **Character set**: the gateway selects US ASCII (`ESC ( B`, SI) after the
  mode switch, as Fnct+T A does by hand. Otherwise the Minitel may stay on
  the French set, where `@ [ \ ] { | } ~` show as accented letters.
  `[line] minitel_charset = "keep"` leaves the set alone.
- **`TERM`**: the gateway checks which of `minitel2-80`, `minitel1b-80` and
  `vt100` the remote host has a terminfo entry for, in that order, and uses
  the first. On Debian, `minitel2-80` comes with the `ncurses-term` package,
  which is common but not always installed; without it the session uses
  `vt100` and the translation layer. Nothing is installed on the remote host.
- **Translation layer**: whatever the program, the gateway passes only what
  the Minitel understands: cursor movement, erase, insert/delete, bold,
  underline, blink and reverse. It drops colours, window titles, bracketed
  paste, scroll regions and the alternate screen. Accented and other
  non-ASCII text becomes plain ASCII (é → e, box drawing → `+ - |`). The
  gateway also asks for `LC_ALL=C` (`[ssh] env`), so programs print ASCII to
  begin with.
- **Speed**: 1200 bit/s with one extra stop bit (see below) is about 109
  characters a second, so a full screen takes about 18 s. The gateway paces
  its output at 105 characters a second (`[line] chars_per_second`). **Ctrl-C** also throws away
  output the gateway has received but not yet shown, so you are not stuck
  waiting for a long listing you interrupted.
- **Full-screen programs**: the line-oriented shell is what has been tested.
  `minitel2-80` has cursor addressing and insert/delete line but no scroll
  region, so full-screen programs (`less`, `nano`, `vim`, `top`) should
  run but redraw slowly at 1200 bit/s. They have not been tried on the
  Minitel yet. `htop` and `tmux` are unlikely to be practical.

## Security

- Passwords are checked by the remote host's sshd only; the gateway has no
  password database. The password is held in memory for the login attempt and
  never written to a log, a file or a command line.
- Host keys are checked against the gateway's own `data\known_hosts`
  (OpenSSH format). A key that has **changed** is always refused, with
  OpenSSH's warning. To accept a legitimately new key, remove the host's line
  from that file.
- `root` is refused by default (`[login] deny_users`). `[login]
  allowed_networks` can limit which addresses can be reached.
- Each field is validated, and nothing typed in the login form is executed by
  the gateway. The one command the gateway runs on the remote host is the
  fixed `TERM` check, after login.
- Limits: 90 s of no typing at a prompt, 300 s for the whole login, 3 failed
  attempts, then it hangs up. `[ssh] idle_timeout` can hang up idle shells.
- The gateway listens on 127.0.0.1 only.
- Each call has its own SSH connection and threads. When the call ends, its
  SSH session is closed, and when the shell ends, the call is hung up.

## Lost packets and BinModem's V.23

BinModem ends a call the moment its receiver doubts the far carrier. On the
75 bit/s channel, one lost RTP packet (20 ms of silence) is enough. Calls
from the Minitel dropped after a few seconds for this reason. The bridge
fills such gaps the way a softphone does: it detects a run of exact digital
zeros (a live line never produces one) and continues the tone from just
before it. Gaps longer than 200 ms are left alone, so a real hang-up is still
seen. `minitel-modem --no-plc` turns this off. `bridge.log` reports the holes
filled after each call.

In the other direction, a lost or late packet damages the characters the
Minitel is receiving. Each damaged one shows as a white block (a parity
error). When characters are sent back to back, the Minitel can also lose
track of which bit is the start bit, and garble the rest of the burst. The
bridge therefore adds one idle bit after every character
(`minitel-modem --extra-stop-bits 1`, the default; `0` turns it off), so the
Minitel finds the next start bit again. This costs 9% of the speed.
Recordings confirm 11 bits per character on the line.

None of this replaces a clean network. Packet loss and jitter between the
PAP2T and FreePBX cause both the white blocks and dropped calls. Wi-Fi is the
usual culprit, especially a crowded 2.4 GHz band. Connect the PAP2T by cable
if you can.

## Troubleshooting

| Symptom | Look at |
|---|---|
| The call is not answered | `logs\bridge.log`: is it `registered=true`? Is something else registered on 504? |
| You hear the tone but no screen | Press Connexion/Fin after the tone. `bridge.log` should show `modem: Data V.23`. |
| The call drops | `bridge.log` at the end of the call: `packets lost`, `holes filled`. Start with `-Record`, then `modem-bridge\target\release\replay-call.exe logs\calls\call-….wav` replays the call through the modem offline and shows when and why the carrier was lost. |
| Junk characters on screen | The Minitel is not in téléinformatique mode: press Fnct+T A. Check that `[line] parity = "even"`. |
| White blocks here and there in the output | Lost or late packets on the way to the Minitel; `bridge.log` shows `packets lost` and `inbound stalls` after the call. Fix the network path to the ATA (see Lost packets). |
| "Connection timed out / refused" | The address, or SSH on that host. |
| "Host key verification failed" with the warning | The host's key changed; see Security. |
| Backspace does not work in a program | Use Correction (sends DEL); check `stty erase` on the host is `^?`. |

## Testing

```powershell
# Unit tests
cd gateway; ..\.venv\Scripts\python.exe -m unittest discover -s tests -v

# The gateway against a real SSH server, with a simulated Minitel
$env:MINITEL_TEST_HOST='192.168.1.144'; $env:MINITEL_TEST_USER='user'; $env:MINITEL_TEST_PASSWORD='...'
..\.venv\Scripts\python.exe -m unittest tests.integration_test -v

# The modem bridge
cd ..\modem-bridge; cargo test --release

# A whole call without the Minitel: a second SIP account calls 504 as a Minitel would
.\target\release\fake-minitel.exe --account freepbx505 --dial 504 --stdin

# A simulated Minitel straight on the gateway's port (no modem)
..\.venv\Scripts\python.exe ..\tools\sim_minitel.py
```

## Licence

The project is under the PolyForm Noncommercial License (`LICENSE.md`), except
`modem-bridge/`. That program links BinModem's crates, which are
GPL-3.0-or-later, so it is GPL-3.0-or-later too. The gateway is a separate
program that only talks to it over a socket.
