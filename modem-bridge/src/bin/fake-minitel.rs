//! fake-minitel: a test caller that behaves like a Minitel on the line.
//!
//! It dials over a SIP account with BinModem's modem in V.23 (this end
//! receives 1200 and sends 75, as a Minitel does), sends every byte as seven
//! data bits with even parity, and prints what arrives with the parity bit
//! stripped. What it types comes from `--send` (scripted, after a pause) and,
//! with `--stdin`, from standard input, a line at a time with CR, as the
//! Minitel's Enter key sends.
//!
//! ```text
//! fake-minitel --account freepbx505 --dial 504 --send "hello" --hold 30
//! fake-minitel --account freepbx505 --dial 504 --stdin
//! ```
//!
//! In scripted text, `\r`, `\n`, `\e` (ESC), `\xNN` and `\\` are understood,
//! and a `--send` of `@wait:<seconds>` pauses, `@expect:<text>` waits (up to
//! `--expect-timeout`) until that text has arrived since the previous expect,
//! and `@env:<NAME>` types the value of that environment variable and CR (for
//! a test password, which then never appears on a command line).

use std::io::{BufRead, Write};
use std::process::ExitCode;
use std::sync::mpsc;
use std::time::{Duration, Instant};

use modem::{Modem, State};

const FS: f64 = 16_000.0;

fn even_parity(b: u8) -> u8 {
    let b = b & 0x7F;
    if b.count_ones() % 2 == 1 { b | 0x80 } else { b }
}

fn unescape(text: &str) -> Vec<u8> {
    let mut out = Vec::new();
    let bytes = text.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'\\' && i + 1 < bytes.len() {
            match bytes[i + 1] {
                b'r' => out.push(b'\r'),
                b'n' => out.push(b'\n'),
                b'e' => out.push(0x1B),
                b'\\' => out.push(b'\\'),
                b'x' if i + 3 < bytes.len() => {
                    let hex = std::str::from_utf8(&bytes[i + 2..i + 4]).unwrap_or("");
                    if let Ok(v) = u8::from_str_radix(hex, 16) {
                        out.push(v);
                        i += 4;
                        continue;
                    }
                    out.push(b'\\');
                    out.push(b'x');
                }
                other => {
                    out.push(b'\\');
                    out.push(other);
                }
            }
            i += 2;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    out
}

enum Step {
    Send(Vec<u8>),
    Wait(Duration),
    Expect(String),
}

fn main() -> ExitCode {
    let mut account: Option<String> = None;
    let mut dial = "504".to_owned();
    let mut steps: Vec<Step> = Vec::new();
    let mut stdin_mode = false;
    let mut hold = 120.0f64;
    let mut settle = 2.0f64;
    let mut parity = true;
    let mut drive = 0.1f32;
    let mut expect_timeout = 60.0f64;
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        let mut value = || rest.next().cloned().unwrap_or_default();
        match arg.as_str() {
            "--account" => account = Some(value()),
            "--dial" => dial = value(),
            "--send" => {
                let v = value();
                steps.push(if let Some(s) = v.strip_prefix("@wait:") {
                    Step::Wait(Duration::from_secs_f64(s.parse().unwrap_or(1.0)))
                } else if let Some(s) = v.strip_prefix("@expect:") {
                    Step::Expect(s.to_owned())
                } else if let Some(name) = v.strip_prefix("@env:") {
                    // A secret (a test password) typed from the environment,
                    // so it is not on the command line. Followed by CR.
                    let mut bytes = std::env::var(name).unwrap_or_default().into_bytes();
                    bytes.push(b'\r');
                    Step::Send(bytes)
                } else {
                    Step::Send(unescape(&v))
                })
            }
            "--stdin" => stdin_mode = true,
            "--hold" => hold = value().parse().unwrap_or(hold),
            "--settle" => settle = value().parse().unwrap_or(settle),
            "--no-parity" => parity = false,
            "--drive" => drive = value().parse().unwrap_or(drive),
            "--expect-timeout" => expect_timeout = value().parse().unwrap_or(expect_timeout),
            "--help" | "-h" => {
                println!(
                    "fake-minitel --account <sip account> [--dial 504] [--send <text|@wait:s|@expect:text>]...\n\
                     \x20            [--stdin] [--hold <s>] [--settle <s>] [--no-parity] [--expect-timeout <s>]\n\
                     Dials in V.23 like a Minitel (receive 1200, send 75, 7E1) and prints what arrives.\n\
                     Exits 0 if the call connected and every @expect was met."
                );
                return ExitCode::SUCCESS;
            }
            other => {
                eprintln!("unknown argument {other}");
                return ExitCode::FAILURE;
            }
        }
    }
    let accounts = match sip::Account::load_default() {
        Ok(a) => a,
        Err(e) => {
            eprintln!("SIP accounts: {e}");
            return ExitCode::FAILURE;
        }
    };
    let Some(acct) = accounts.into_iter().find(|a| account.as_deref().is_none_or(|n| a.name == n)) else {
        eprintln!("no such SIP account");
        return ExitCode::FAILURE;
    };
    let line = match sip::Line::open(acct, FS) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("SIP line: {e}");
            return ExitCode::FAILURE;
        }
    };

    let (tx, rx) = mpsc::channel::<Vec<u8>>();
    if stdin_mode {
        std::thread::spawn(move || {
            for l in std::io::stdin().lock().lines() {
                let Ok(l) = l else { break };
                let mut bytes = unescape(&l);
                bytes.push(b'\r');
                if tx.send(bytes).is_err() {
                    break;
                }
            }
        });
    }

    let started = Instant::now();
    let note = |t: &str| eprintln!("[{:7.2}] {t}", started.elapsed().as_secs_f64());
    let mut modem = Modem::new(FS);
    for text in ["AT+MS=V23C,0", "ATS2=255", &format!("ATD{dial}")] {
        for b in text.bytes().chain(std::iter::once(b'\r')) {
            modem.feed_dte(b);
        }
    }
    modem.take_dte();

    let mut from_line = Vec::with_capacity(4096);
    let mut to_line = Vec::with_capacity(4096);
    let mut connected_at: Option<Instant> = None;
    let mut ever_connected = false;
    let mut call_active = false;
    let mut had_call = false;
    let mut over_at: Option<Instant> = None;
    let mut steps = steps.into_iter();
    let mut busy_until = Instant::now();
    let mut expecting: Option<(String, Instant)> = None;
    let mut heard = String::new();
    let mut failed_expect = false;
    let mut phase = "";

    loop {
        for said in line.poll() {
            note(&said);
        }
        if let Some(n) = modem.take_dial_request() {
            line.dial(&n);
        }
        let was = call_active;
        call_active = line.up() || sip::ua::state::is_a_call(&line.status().call);
        let busy = modem.state() != State::Command;
        if busy && call_active {
            had_call = true;
        }
        if was && !call_active {
            if busy {
                note("the call is over");
                modem.carrier_lost();
            }
            over_at.get_or_insert_with(Instant::now);
        } else if call_active && !busy && had_call {
            line.hang_up();
            had_call = false;
        }

        from_line.clear();
        line.receive(&mut from_line);
        if from_line.is_empty() {
            std::thread::sleep(Duration::from_millis(2));
        } else {
            to_line.clear();
            for &s in &from_line {
                to_line.push(modem.step(f64::from(s)) as f32 * drive);
            }
            line.transmit(&to_line);
        }
        if modem.line_phase() != phase {
            phase = modem.line_phase();
            note(&format!("phase: {phase}"));
        }

        let got = modem.take_dte();
        if modem.state() == State::Data {
            if connected_at.is_none() {
                connected_at = Some(Instant::now());
                ever_connected = true;
                note(&format!("connected: {} {:?}", modem.standard(), modem.rate()));
                busy_until = Instant::now() + Duration::from_secs_f64(settle);
                continue; // what came before data mode was result codes
            }
            if !got.is_empty() {
                let text: Vec<u8> = got.iter().map(|b| b & 0x7F).collect();
                let mut out = std::io::stdout().lock();
                let _ = out.write_all(&text);
                let _ = out.flush();
                heard.push_str(&String::from_utf8_lossy(&text));
            }
            if let Some((want, since)) = &expecting {
                if heard.contains(want.as_str()) {
                    note(&format!("expect met: {want:?}"));
                    heard.clear();
                    expecting = None;
                } else if since.elapsed().as_secs_f64() > expect_timeout {
                    note(&format!("expect FAILED: {want:?}"));
                    failed_expect = true;
                    modem.hang_up();
                    expecting = None;
                }
            } else if Instant::now() >= busy_until && modem.queued() == 0 {
                match steps.next() {
                    Some(Step::Send(bytes)) => {
                        note(&format!("sending {} bytes", bytes.len()));
                        for b in bytes {
                            modem.feed_dte(if parity { even_parity(b) } else { b });
                        }
                    }
                    Some(Step::Wait(d)) => busy_until = Instant::now() + d,
                    Some(Step::Expect(t)) => expecting = Some((t, Instant::now())),
                    None => {}
                }
            }
            while let Ok(bytes) = rx.try_recv() {
                for b in bytes {
                    modem.feed_dte(if parity { even_parity(b) } else { b });
                }
            }
            if connected_at.is_some_and(|t| t.elapsed().as_secs_f64() > hold) {
                note("held long enough; hanging up");
                modem.hang_up();
            }
        } else if connected_at.is_some() {
            connected_at = None;
            note("modem back in command state");
        }
        if over_at.is_some_and(|t| t.elapsed() > Duration::from_secs(1)) {
            break;
        }
        if !ever_connected && started.elapsed() > Duration::from_secs(60) {
            note("never connected");
            line.hang_up();
            std::thread::sleep(Duration::from_millis(300));
            break;
        }
    }
    if ever_connected && !failed_expect { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}
