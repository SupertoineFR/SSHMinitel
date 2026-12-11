//! replay-call: feed a call recorded by `minitel-modem --record` back into
//! BinModem's answering modem, offline, and report what it did and when.
//!
//! ```text
//! replay-call call-1234.wav [--no-plc] [--init "AT+MS=V23C,0"]...
//! ```
//!
//! The left channel (what the line delivered) is stepped through a fresh
//! modem that has answered with the same AT setup as the bridge. Because
//! the modem is driven only by what it hears, the replay reproduces the call:
//! the handshake, the characters received, and the moment the carrier was
//! judged lost. Around a loss it prints the signal's level, so a dropout, a
//! fade, or a glitch can be told apart.

use std::process::ExitCode;

use modem::{Modem, State};

#[path = "../plc.rs"]
mod plc;

const FS: f64 = 16_000.0;

fn read_wav_left(path: &str) -> Result<(Vec<f32>, u32), String> {
    let b = std::fs::read(path).map_err(|e| format!("{path}: {e}"))?;
    if b.len() < 44 || &b[0..4] != b"RIFF" || &b[8..12] != b"WAVE" {
        return Err("not a WAV file".into());
    }
    let mut at = 12;
    let (mut channels, mut rate, mut bits) = (0u16, 0u32, 0u16);
    while at + 8 <= b.len() {
        let id = &b[at..at + 4];
        let len = u32::from_le_bytes(b[at + 4..at + 8].try_into().unwrap()) as usize;
        let body = &b[at + 8..(at + 8 + len).min(b.len())];
        if id == b"fmt " {
            channels = u16::from_le_bytes([body[2], body[3]]);
            rate = u32::from_le_bytes(body[4..8].try_into().unwrap());
            bits = u16::from_le_bytes([body[14], body[15]]);
        } else if id == b"data" {
            if bits != 16 || channels == 0 {
                return Err("wants 16-bit PCM".into());
            }
            let step = 2 * channels as usize;
            let left = body.chunks_exact(step).map(|f| f32::from(i16::from_le_bytes([f[0], f[1]])) / 32767.0).collect();
            return Ok((left, rate));
        }
        at += 8 + len + (len & 1);
    }
    Err("no data chunk".into())
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut path = None;
    let mut use_plc = true;
    let mut init: Vec<String> = Vec::new();
    let mut rest = args.iter();
    while let Some(a) = rest.next() {
        match a.as_str() {
            "--no-plc" => use_plc = false,
            "--init" => init.push(rest.next().cloned().unwrap_or_default()),
            other => path = Some(other.to_owned()),
        }
    }
    let Some(path) = path else {
        eprintln!("replay-call <call.wav> [--no-plc] [--init <AT line>]...");
        return ExitCode::FAILURE;
    };
    if init.is_empty() {
        init = vec!["AT+MS=V23C,0".into(), "ATS2=255".into()];
    }
    let (mut samples, rate) = match read_wav_left(&path) {
        Ok(x) => x,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::FAILURE;
        }
    };
    if f64::from(rate) != FS {
        eprintln!("recorded at {rate} Hz; the modem runs at {FS}");
        return ExitCode::FAILURE;
    }
    let mut m = Modem::new(FS);
    for t in init.iter().map(String::as_str).chain(["ATA"]) {
        for b in t.bytes().chain(std::iter::once(b'\r')) {
            m.feed_dte(b);
        }
    }
    m.take_answer_request();
    m.take_dte();

    let mut plc = plc::Concealer::new(FS);
    let mut was = m.state();
    let mut phase = "";
    let mut received = Vec::new();
    let mut in_data = false;
    let block = 320;
    let mut i = 0;
    while i < samples.len() {
        let end = (i + block).min(samples.len());
        let mut chunk = samples[i..end].to_vec();
        plc.process(&mut chunk, use_plc && m.state() == State::Data);
        for (k, s) in chunk.iter().enumerate() {
            m.step(f64::from(*s));
            let t = (i + k) as f64 / FS;
            if m.line_phase() != phase {
                phase = m.line_phase();
                println!("[{t:8.3}] phase: {phase}");
            }
            if m.state() != was {
                was = m.state();
                println!("[{t:8.3}] modem: {was:?}");
                if was == State::Data {
                    in_data = true;
                } else if in_data {
                    in_data = false;
                    let at = i + k;
                    println!("[{t:8.3}] CARRIER LOST. Level around it (rms per 5 ms, from -100 ms):");
                    let from = at.saturating_sub(1600);
                    let to = (at + 800).min(samples.len());
                    let mut row = String::new();
                    for w in samples[from..to].chunks(80) {
                        let rms = (w.iter().map(|x| x * x).sum::<f32>() / w.len() as f32).sqrt();
                        let zeros = w.iter().filter(|x| **x == 0.0).count();
                        row.push_str(&format!("{:.3}{} ", rms, if zeros > 10 { "z" } else { "" }));
                    }
                    println!("    {row}");
                }
            }
            let got = m.take_dte();
            if was == State::Data {
                received.extend(got.iter().map(|b| b & 0x7F));
            }
        }
        i = end;
    }
    samples.clear();
    println!(
        "received {} characters: {:?}",
        received.len(),
        String::from_utf8_lossy(&received)
    );
    println!("lost-packet holes filled: {} ({} samples)", plc.holes, plc.filled_samples);
    ExitCode::SUCCESS
}
