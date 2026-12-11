//! minitel-modem: a dial-in modem on a SIP line, with each call handed to a
//! TCP service.
//!
//! BinModem can answer a SIP call (`modem-sip --answer`, or the window with
//! `--answer-as modem`), and it can put an answered call through to a board
//! over a socket (`binmodem --answer --bbs`), but only on a sound card. This
//! program is the combination of the two, built from BinModem's own `modem`
//! and `sip` crates with nothing in them changed:
//!
//! - it registers the SIP account and waits;
//! - when a call rings it answers it after a short delay (`--answer-after`);
//! - once the modem is in data mode it opens a TCP connection to the service
//!   (`--service`, default 127.0.0.1:2323) and carries bytes both ways,
//!   unchanged (no telnet, no parity handling: the service sees the line);
//! - the call ending closes the socket, and the service closing the socket
//!   hangs the call up once the last octets have left the modem;
//! - then it waits for the next call. One call at a time.
//!
//! The modem's escape sequence (`+++`) is turned off with `ATS2=255`, so
//! nothing the service sends can drop the modem into command state.

use std::io::{ErrorKind, Read, Write};
use std::net::{Shutdown, TcpStream, ToSocketAddrs};
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::{Duration, Instant};

use modem::{Modem, State};

mod plc;
mod wav;

/// The rate the modem runs at on a SIP line, as in BinModem's window.
const FS: f64 = 16_000.0;

struct Options {
    accounts: Option<PathBuf>,
    account: Option<String>,
    service: String,
    init: Vec<String>,
    answer_after: Duration,
    drive: f32,
    room: usize,
    max_call: Option<Duration>,
    plc: bool,
    record_dir: Option<PathBuf>,
    extra_stop_bits: u32,
}

fn usage() {
    println!(
        "minitel-modem --account <name> [--accounts <sip.txt>] [--service <host:port>]\n\
         \x20             [--carrier <AT+MS mode>] [--init <AT line>]... [--answer-after <ms>]\n\
         \x20             [--drive <0..1>] [--room <octets>] [--max-call <s>]\n\
         \n\
         Registers the SIP account (a [section] of BinModem's sip.txt; the window's own file\n\
         unless --accounts names one), answers each incoming call, and once the modem is\n\
         connected puts the call through to the TCP service, raw, one connection per call.\n\
         \n\
         --carrier V23C   the modulation (default V23C: send 1200, receive 75, as a\n\
         \x20                Minitel expects). Sent as AT+MS=<carrier>,0 (automode off).\n\
         --init <line>    AT lines typed at start-up, replacing the default\n\
         \x20                'AT+MS=V23C,0' and 'ATS2=255'. Repeat for several.\n\
         --answer-after   ms between the ring and answering (default 1000).\n\
         --drive          transmit level as a multiple of the modem's output (default 0.1).\n\
         --room           octets held for the modem before the service is read further\n\
         \x20                (default 64: about half a second at 1200 bit/s).\n\
         --extra-stop-bits <n>  idle bits after each character sent (default 1). With 0,\n\
         \x20                characters go back to back and a receiver that slips after a\n\
         \x20                line glitch can misread a long run of them; 1 lets it resync.\n\
         --max-call       hang up after this many seconds (default: never).\n\
         --no-plc         do not fill lost RTP packets (see src/plc.rs).\n\
         --record <dir>   write each call to <dir>/call-<time>.wav: left = heard\n\
         \x20                (as the SIP line delivered it), right = sent. For diagnosis."
    );
}

fn parse() -> Result<Option<Options>, String> {
    let mut o = Options {
        accounts: None,
        account: None,
        service: "127.0.0.1:2323".to_owned(),
        init: Vec::new(),
        answer_after: Duration::from_millis(1000),
        drive: 0.1,
        room: 64,
        max_call: None,
        plc: true,
        record_dir: None,
        extra_stop_bits: 1,
    };
    let mut carrier = "V23C".to_owned();
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        let mut value = || rest.next().cloned().ok_or_else(|| format!("{arg} needs a value"));
        match arg.as_str() {
            "--accounts" => o.accounts = Some(PathBuf::from(value()?)),
            "--account" => o.account = Some(value()?),
            "--service" => o.service = value()?,
            "--carrier" => carrier = value()?.to_ascii_uppercase(),
            "--init" => o.init.push(value()?),
            "--answer-after" => {
                o.answer_after = Duration::from_millis(value()?.parse().map_err(|_| "--answer-after takes milliseconds")?)
            }
            "--drive" => {
                let d: f32 = value()?.parse().map_err(|_| "--drive takes a number")?;
                if !(d > 0.0 && d <= 1.0) {
                    return Err("--drive is above 0 and at most 1".into());
                }
                o.drive = d;
            }
            "--room" => o.room = value()?.parse().map_err(|_| "--room takes a number of octets")?,
            "--max-call" => {
                o.max_call = Some(Duration::from_secs(value()?.parse().map_err(|_| "--max-call takes seconds")?))
            }
            "--no-plc" => o.plc = false,
            "--extra-stop-bits" => {
                o.extra_stop_bits = value()?.parse().map_err(|_| "--extra-stop-bits takes a number")?;
                if o.extra_stop_bits > 10 {
                    return Err("--extra-stop-bits is at most 10".into());
                }
            }
            "--record" => o.record_dir = Some(PathBuf::from(value()?)),
            "--help" | "-h" => {
                usage();
                return Ok(None);
            }
            other => return Err(format!("unknown argument {other}; see --help")),
        }
    }
    if o.init.is_empty() {
        o.init = vec![format!("AT+MS={carrier},0"), "ATS2=255".to_owned()];
    }
    o.room = o.room.max(1);
    Ok(Some(o))
}

fn main() -> ExitCode {
    let options = match parse() {
        Ok(Some(o)) => o,
        Ok(None) => return ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::FAILURE;
        }
    };
    let accounts = match &options.accounts {
        Some(path) => sip::Account::load(path),
        None => sip::Account::load_default(),
    };
    let accounts = match accounts {
        Ok(a) => a,
        Err(e) => {
            eprintln!("the SIP account file will not read: {e}");
            return ExitCode::FAILURE;
        }
    };
    let Some(account) = accounts.into_iter().find(|a| options.account.as_deref().is_none_or(|n| a.name == n)) else {
        eprintln!("no such SIP account; --account names a [section] of the file (binmodem --accounts lists them)");
        return ExitCode::FAILURE;
    };
    let name = account.name.clone();
    let line = match sip::Line::open(account, FS) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("could not open the SIP line: {e}");
            return ExitCode::FAILURE;
        }
    };
    run(&line, &name, &options);
    ExitCode::SUCCESS
}

/// The connection to the service for the call in progress.
struct Session {
    socket: TcpStream,
    /// Bytes from the caller that the socket has not taken yet.
    pending: Vec<u8>,
    to_service: u64,
    from_service: u64,
}

fn log(started: Instant, text: &str) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "[{:9.2}] {text}", started.elapsed().as_secs_f64());
    let _ = out.flush();
}

fn connect(address: &str) -> Result<TcpStream, String> {
    let addrs = address.to_socket_addrs().map_err(|e| format!("cannot resolve {address}: {e}"))?;
    let mut last = format!("no address for {address}");
    for addr in addrs {
        match TcpStream::connect_timeout(&addr, Duration::from_secs(3)) {
            Ok(s) => {
                s.set_nonblocking(true).map_err(|e| e.to_string())?;
                let _ = s.set_nodelay(true);
                return Ok(s);
            }
            Err(e) => last = format!("{addr}: {e}"),
        }
    }
    Err(last)
}

fn run(line: &sip::Line, name: &str, o: &Options) {
    let started = Instant::now();
    let note = |text: &str| log(started, text);
    note(&format!(
        "minitel-modem: SIP account [{name}], calls go to {}; init {:?}; ctrl-c to stop",
        o.service, o.init
    ));

    let mut modem = Modem::new(FS);
    for text in &o.init {
        for b in text.bytes().chain(std::iter::once(b'\r')) {
            modem.feed_dte(b);
        }
        let said = modem.take_dte();
        note(&format!("init {text}: {}", String::from_utf8_lossy(&said).trim()));
    }

    let mut from_line: Vec<f32> = Vec::with_capacity(4096);
    let mut to_line: Vec<f32> = Vec::with_capacity(4096);
    let mut phase = "";
    let mut was = State::Command;
    let mut call_active = false;
    let mut had_the_call = false;
    let mut asked_to_hang_up = false;
    let mut ringing_since: Option<Instant> = None;
    let mut connected_at: Option<Instant> = None;
    let mut session: Option<Session> = None;
    // The service hung up: when, so the last screen can drain first.
    let mut closing_since: Option<Instant> = None;
    let mut calls = 0u64;
    let mut last_progress = String::new();
    let mut concealer = plc::Concealer::new(FS);
    // (heard, sent) samples of the call in progress, for --record.
    let mut recording: Option<Vec<[f32; 2]>> = None;
    // Octets from the service waiting to go to the caller, and the samples
    // since the last one was handed to the modem. They are handed over one
    // at a time, a character plus `extra_stop_bits` apart, because the
    // modem sends whatever it is given back to back (see `--extra-stop-bits`).
    let mut outq: std::collections::VecDeque<u8> = std::collections::VecDeque::new();
    let mut since_byte = f64::INFINITY;

    loop {
        // SIP: registration, an incoming call, the far end hanging up.
        for said in line.poll() {
            note(&said);
            if said.contains("ATA to answer") && modem.state() == State::Command && ringing_since.is_none() {
                ringing_since = Some(Instant::now());
            }
        }
        let progress = line.progress();
        let summary = format!("registered={} call={}", progress.registered, progress.call);
        if summary != last_progress {
            note(&format!("sip: {summary}"));
            last_progress = summary;
        }
        if let Some(since) = ringing_since
            && since.elapsed() >= o.answer_after
        {
            ringing_since = None;
            note("answering (ATA)");
            for b in *b"ATA\r" {
                modem.feed_dte(b);
            }
        }
        if modem.take_answer_request() {
            line.answer();
        }
        if let Some(number) = modem.take_dial_request() {
            note(&format!("ignoring a request to dial {number}: this end only answers"));
        }

        // The call and the modem keep each other honest, as in modem-sip.
        let was_active = call_active;
        call_active = line.up() || sip::ua::state::is_a_call(&line.status().call);
        let busy = modem.state() != State::Command;
        if busy && call_active {
            had_the_call = true;
        }
        if was_active && !call_active && busy {
            note("the call is over; telling the modem");
            modem.carrier_lost();
        } else if call_active && !busy && had_the_call && !asked_to_hang_up {
            note("the modem has hung up; ending the call");
            line.hang_up();
            asked_to_hang_up = true;
        }
        if !call_active {
            had_the_call = false;
            asked_to_hang_up = false;
            if ringing_since.is_some() && !sip::ua::state::is_a_call(&line.status().call) {
                // Rang off before we answered.
                ringing_since = None;
            }
        }

        // The line is the clock.
        from_line.clear();
        line.receive(&mut from_line);
        if from_line.is_empty() {
            std::thread::sleep(Duration::from_millis(2));
        } else {
            if o.record_dir.is_some() && recording.is_none() && call_active {
                recording = Some(Vec::with_capacity(16_000 * 120));
            }
            let heard_start = recording.as_ref().map(Vec::len);
            if let Some(rec) = recording.as_mut() {
                rec.extend(from_line.iter().map(|s| [*s, 0.0]));
            }
            // Fill lost packets once the call is up (see plc.rs).
            concealer.process(&mut from_line, o.plc && modem.state() == State::Data);
            to_line.clear();
            // A character is a start bit, 8 bits (7 + parity for a Minitel)
            // and a stop bit; the extra stop bits are idle mark after it.
            let spacing = if o.extra_stop_bits == 0 {
                0.0
            } else {
                let rate = f64::from(modem.transmit_rate().unwrap_or(1200).max(1));
                FS / rate * f64::from(10 + o.extra_stop_bits)
            };
            let feeding = modem.state() == State::Data;
            for &s in &from_line {
                if feeding {
                    while since_byte >= spacing
                        && let Some(b) = outq.pop_front()
                    {
                        modem.feed_dte(b);
                        since_byte = 0.0;
                        if spacing > 0.0 {
                            break;
                        }
                    }
                }
                since_byte += 1.0;
                let out = modem.step(f64::from(s)) as f32;
                let drive = if modem.exact_levels() { 1.0 } else { o.drive };
                to_line.push(out * drive);
            }
            line.transmit(&to_line);
            if let (Some(rec), Some(at)) = (recording.as_mut(), heard_start) {
                for (pair, sent) in rec[at..].iter_mut().zip(&to_line) {
                    pair[1] = *sent;
                }
            }
        }
        if !call_active
            && let Some(rec) = recording.take()
            && let Some(dir) = &o.record_dir
        {
            let stamp = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(0);
            let path = dir.join(format!("call-{stamp}.wav"));
            match std::fs::create_dir_all(dir).and_then(|()| wav::write_stereo(&path, &rec, FS as u32)) {
                Ok(()) => note(&format!("recorded {:.1} s to {}", rec.len() as f64 / FS, path.display())),
                Err(e) => note(&format!("could not write {}: {e}", path.display())),
            }
        }

        for said in modem.take_line_notes() {
            note(&format!("  line: {said}"));
        }
        if modem.line_phase() != phase {
            phase = modem.line_phase();
            note(&format!("phase: {phase}"));
        }

        let from_caller = modem.take_dte();
        let state = modem.state();
        if state != was {
            was = state;
            let detail = match modem.rate() {
                Some(r) => format!(" {} {r} bit/s", modem.standard()),
                None => String::new(),
            };
            note(&format!("modem: {state:?}{detail}"));
            if state == State::Data && session.is_none() && closing_since.is_none() {
                calls += 1;
                concealer.reset_counts();
                connected_at = Some(Instant::now());
                match connect(&o.service) {
                    Ok(socket) => {
                        note(&format!("call {calls}: put through to {}", o.service));
                        session = Some(Session { socket, pending: Vec::new(), to_service: 0, from_service: 0 });
                    }
                    Err(e) => {
                        note(&format!("call {calls}: the service is not answering ({e}); hanging up"));
                        modem.hang_up();
                    }
                }
                // Result codes said before data mode are not the caller's.
                continue;
            }
            if state == State::Command {
                if let Some(s) = session.take() {
                    note(&format!(
                        "call {calls} ended: {} octets to the service, {} from it; {} lost-packet holes filled ({:.0} ms)",
                        s.to_service,
                        s.from_service,
                        concealer.holes,
                        concealer.filled_samples as f64 / FS * 1000.0
                    ));
                    let _ = s.socket.shutdown(Shutdown::Both);
                }
                closing_since = None;
                connected_at = None;
                outq.clear();
                since_byte = f64::INFINITY;
            }
        }
        if state != State::Data {
            if !from_caller.is_empty() && session.is_none() {
                note(&format!("modem said: {}", String::from_utf8_lossy(&from_caller).trim()));
            }
            continue;
        }

        if let Some(at) = connected_at
            && o.max_call.is_some_and(|m| at.elapsed() >= m)
        {
            note("the call reached --max-call; hanging up");
            modem.hang_up();
            connected_at = None;
        }

        if let Some(since) = closing_since {
            // The service has gone; hang up once its last words are out.
            let waited = since.elapsed();
            if (outq.is_empty() && modem.queued() == 0 && waited >= Duration::from_millis(800))
                || waited >= Duration::from_secs(20)
            {
                note("the service's last octets are out; hanging up");
                modem.hang_up();
                closing_since = None;
            }
            continue;
        }

        let Some(s) = session.as_mut() else { continue };
        let mut gone: Option<String> = None;
        s.pending.extend_from_slice(&from_caller);
        while !s.pending.is_empty() {
            match s.socket.write(&s.pending) {
                Ok(0) => {
                    gone = Some("the service closed the connection".into());
                    break;
                }
                Ok(n) => {
                    s.to_service += n as u64;
                    s.pending.drain(..n);
                }
                Err(e) if e.kind() == ErrorKind::WouldBlock => break,
                Err(e) if e.kind() == ErrorKind::Interrupted => {}
                Err(e) => {
                    gone = Some(format!("lost the service: {e}"));
                    break;
                }
            }
        }
        // As much as the modem has room for; the service waits on TCP
        // otherwise, as a board on a serial port waited on CTS.
        // (Without error control the modem turns octets into line bits as
        // soon as it has them, so the backlog that matters is ours.)
        let mut buf = [0u8; 256];
        while gone.is_none() && outq.len() + modem.queued() < o.room {
            let want = (o.room - outq.len() - modem.queued()).min(buf.len());
            match s.socket.read(&mut buf[..want]) {
                Ok(0) => gone = Some("the service closed the connection".into()),
                Ok(n) => {
                    s.from_service += n as u64;
                    outq.extend(&buf[..n]);
                }
                Err(e) if e.kind() == ErrorKind::WouldBlock => break,
                Err(e) if e.kind() == ErrorKind::Interrupted => {}
                Err(e) => gone = Some(format!("lost the service: {e}")),
            }
        }
        if let Some(why) = gone {
            note(&format!(
                "call {calls}: {why} ({} octets to it, {} from it); the modem follows once its last screen is out",
                s.to_service, s.from_service
            ));
            session = None;
            closing_since = Some(Instant::now());
        }
    }
}
