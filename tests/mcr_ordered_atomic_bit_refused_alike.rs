//! `meta.dat` `flags_ext` bit 1, `FLAG_EXT_MCR_ORDERED_ATOMIC_EVENTS` (0x2),
//! declares that an MCR recording's per-thread event streams may hold
//! `evSyncOrderedAtomic` (type 141), one 64-byte stored event for an ordered
//! atomic's acquire and release (`internal-files.md` §"Extended flags
//! (`flags_ext`)"). Unknown extended bits MUST be
//! refused, naming them, and a reader whose `meta.dat` parse refuses MUST NOT
//! read a stream. A walker that predates type 141 slices it by its size and
//! prints it as one unknown event, so a recording read without the bit shows
//! one event where the recording holds two, with a geid missing; the bit makes
//! such a reader refuse the recording by name instead.
//!
//! Each reader is held to what it implements. The Rust `decode_meta_dat`, the
//! Nim `readMetaDat` (through the C ABI's `ct_read_meta_dat`,
//! `MetaDatReader`) and `ct-print` are each probed with a header carrying one
//! extended bit, for bits 0, 1 and 2; the bits a reader accepts are its mask.
//! For every container below each reader must then do exactly one thing:
//!
//! * (a) refuse it, naming `flags_ext & !mask` and `flags_ext` (or "extended
//!   flag"); `ct-print` exits non-zero and prints no event; or
//! * (b) when `flags_ext & !mask` is 0, read it: the decoders return the word
//!   and the MCR block, and `ct-print` expands the type-141 event into the
//!   acquire at geid 10 and the release at geid 11, then the ordinary event at
//!   12, and counts three thread events.
//!
//! The stored event, little-endian: the 26-byte event header (type 141, size
//! 64, geid g, tick t), the acquire's 30-byte payload, and the release's turn
//! as one u64. It stands for two events, byte for byte as if each had been
//! stored: the acquire (type 1, size 56, geid g, tick t) with that payload,
//! and the release (type 2, size 46, geid g + 1, tick t + 1), whose payload is
//! the acquire's address, the tag (u32 0x544F4154) at offset 8, and the turn.
//!
//! A `ct-print` that implements bit 1 also refuses a type-141 event in a
//! recording that does not declare the bit, and one whose size is not 64.
//!
//! The readers this repository pins predate bit 1 (mask `0x1`) and take (a),
//! naming `0x00000002`; readers that implement it take (b). The libraries run
//! this suite against their own changes, so both must pass.
//!
//! The containers are built here: a `meta.dat` with the MCR block and the
//! word under test, and one thread stream `t00000000001` holding a type-141
//! event at geid 10 laid out as above, then an ordinary event at geid 12.
//!
//! "Without walking": the same container with a corrupt event after those two
//! (a header whose size runs past the stream's end) is refused by a
//! `ct-print` that lacks a declared bit naming the bits, never the corrupt
//! event; with `flags_ext = 0` and the ordinary event before the corrupt one,
//! `ct-print` reaches it and fails on its size. No reader implements bit 2, so the
//! `0x6` case proves the order whatever the readers implement.
//!
//! Controls: the same header with `flags_ext = 0` is read by every reader,
//! and `ct-print` reads it over a stream holding the ordinary event only (a
//! type 141 is not well-formed without the bit).
//!
//! No mocks: the real CTFS writer builds the containers; the real Rust
//! decoder, the real Nim decoder and the real `ct-print` read them.

use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::{Mutex, MutexGuard, PoisonError};

use codetracer_ctfs::{CtfsReader, CtfsWriter};
use codetracer_trace_writer::meta_dat::{AtomicMode, McrFields, MetaDatBlocks, TickSource, decode_meta_dat, encode_meta_dat_with_blocks};
use codetracer_trace_writer_nim::MetaDatReader;

/// `FLAG_EXT_HAS_SOURCE_RELOAD`.
const BIT_0: u32 = 0x1;
/// `FLAG_EXT_MCR_ORDERED_ATOMIC_EVENTS`.
const BIT_1: u32 = 0x2;
/// An extended bit no reader implements yet.
const BIT_2: u32 = 0x4;

/// The Nim library is single-threaded: one test at a time drives it.
static NIM_TEST_LOCK: Mutex<()> = Mutex::new(());

fn nim_lock() -> MutexGuard<'static, ()> {
    NIM_TEST_LOCK.lock().unwrap_or_else(PoisonError::into_inner)
}

const TID: u32 = 1;
const G: u64 = 10;
const T: u64 = 10;
const ADDRESS: u64 = 0x0000_7F12_3456_7890;
const TATO: u32 = 0x544F_4154;
const INDEX: u32 = 7;
const PRE_VALUE: u64 = 0x1122_3344_5566_7788;
const SITE_META: u64 = 0x0000_5555_1234_5678 | 0x0000_8000_0000_0000;
const TURN: u64 = 0x0000_0001_DEAD_BEEF;
const ORDINARY_PAYLOAD: [u8; 8] = [1, 2, 3, 4, 5, 6, 7, 8];

/// A thread stream event's header: type u16, size u32,
/// `ct_tid` u32, geid u64, tick u64, little-endian, 26 bytes.
fn header(event_type: u16, size: u32, geid: u64, tick: u64) -> Vec<u8> {
    let mut h = Vec::with_capacity(26);
    h.extend_from_slice(&event_type.to_le_bytes());
    h.extend_from_slice(&size.to_le_bytes());
    h.extend_from_slice(&TID.to_le_bytes());
    h.extend_from_slice(&geid.to_le_bytes());
    h.extend_from_slice(&tick.to_le_bytes());
    assert_eq!(h.len(), 26);
    h
}

/// The v2 ordered acquire's payload: address @0, `'TATO'` @8, index @12,
/// pre-value @16, `siteMeta` 6 B @24.
fn acquire_payload() -> Vec<u8> {
    let mut p = Vec::with_capacity(30);
    p.extend_from_slice(&ADDRESS.to_le_bytes());
    p.extend_from_slice(&TATO.to_le_bytes());
    p.extend_from_slice(&INDEX.to_le_bytes());
    p.extend_from_slice(&PRE_VALUE.to_le_bytes());
    p.extend_from_slice(&SITE_META.to_le_bytes()[..6]);
    assert_eq!(p.len(), 30);
    p
}

/// The ordered release's payload: address @0, `'TATO'` @8, the turn @12 as
/// its low and high u32.
fn release_payload() -> Vec<u8> {
    let mut p = Vec::with_capacity(20);
    p.extend_from_slice(&ADDRESS.to_le_bytes());
    p.extend_from_slice(&TATO.to_le_bytes());
    p.extend_from_slice(&(TURN as u32).to_le_bytes());
    p.extend_from_slice(&((TURN >> 32) as u32).to_le_bytes());
    assert_eq!(p.len(), 20);
    p
}

/// `evSyncOrderedAtomic`: the header (type 141, size 64,
/// geid `g`, tick `t`), the acquire's 30-byte payload, then the release's
/// turn as one u64.
fn ordered_atomic_event() -> Vec<u8> {
    let e = [header(141, 64, G, T), acquire_payload(), TURN.to_le_bytes().to_vec()].concat();
    assert_eq!(e.len(), 64);
    e
}

/// An ordinary event after the pair the stored one stands for: type 0 with an
/// 8-byte payload, at geid `g + 2`.
fn ordinary_event() -> Vec<u8> {
    [header(0, 34, G + 2, T + 2), ORDINARY_PAYLOAD.to_vec()].concat()
}

/// A final event whose size runs past the end of the stream.
fn corrupt_event() -> Vec<u8> {
    header(0, 1000, G + 3, T + 3)
}

/// A type-141 event one byte short, its size field saying so, then the
/// ordinary event.
fn short_s1_stream() -> Vec<u8> {
    let payload = [acquire_payload(), TURN.to_le_bytes()[..7].to_vec()].concat();
    let e = [header(141, 63, G, T), payload].concat();
    assert_eq!(e.len(), 63);
    [e, ordinary_event()].concat()
}

fn s1_stream() -> Vec<u8> {
    [ordered_atomic_event(), ordinary_event()].concat()
}

fn s1_stream_then_corrupt() -> Vec<u8> {
    [ordered_atomic_event(), ordinary_event(), corrupt_event()].concat()
}

fn meta_dat(ext: u32) -> Vec<u8> {
    let blocks = MetaDatBlocks {
        mcr: Some(McrFields {
            tick_source: TickSource::PerfCounter,
            total_threads: 1,
            atomic_mode: AtomicMode::SeqCst,
            total_events: 3,
            total_checkpoints: 0,
            start_time_unix_us: 1_760_000_000_000_000,
            platform: "linux-x86_64".into(),
            tick_granularity: "ns".into(),
            tick_source_str: "perf_counter".into(),
            atomic_mode_str: "seq_cst".into(),
            start_time_str: "2026-10-05T22:00:00Z".into(),
            hook_profile: "default".into(),
            hook_strategies: vec!["ldpreload".into()],
        }),
        ..MetaDatBlocks::default()
    };
    encode_meta_dat_with_blocks(
        "01949fcc-7d92-7e9c-aaaa-bbbbbbbbbbbb",
        "/synthetic/program",
        &[],
        "/synthetic",
        "mcr",
        0,
        ext,
        &blocks,
    )
}

/// A one-thread MCR bundle: `meta.dat` declaring `ext`, and `t00000000001`.
fn container(dir: &Path, name: &str, ext: u32, stream: &[u8]) -> PathBuf {
    let ct = dir.join(format!("{name}.ct"));
    let mut w = CtfsWriter::create(&ct, 4096, 31).unwrap();
    let h = w.add_file("meta.dat").unwrap();
    w.write(h, &meta_dat(ext)).unwrap();
    let h = w.add_file(&format!("t{TID:011}")).unwrap();
    w.write(h, stream).unwrap();
    w.close().unwrap();
    ct
}

fn meta_dat_of(ct: &Path) -> Vec<u8> {
    CtfsReader::open(ct).unwrap().read_file("meta.dat").unwrap()
}

/// The production `ct-print`: the one the entry gate's runtime constructor
/// built from the locked Nim source (`$ENTRY_NIM_ENVIRONMENT_ROOT/ct-print`),
/// else one built in the sibling checkout. Absent, the test fails.
fn ct_print() -> PathBuf {
    let candidates = std::env::var_os("ENTRY_NIM_ENVIRONMENT_ROOT")
        .map(|root| PathBuf::from(root).join("ct-print"))
        .into_iter()
        .chain([Path::new(env!("CARGO_MANIFEST_DIR")).join("../codetracer-trace-format-nim/ct-print")]);
    let found = candidates.into_iter().find(|p| p.exists());
    found.unwrap_or_else(|| {
        panic!(
            "no ct-print: neither $ENTRY_NIM_ENVIRONMENT_ROOT/ct-print nor \
             ../codetracer-trace-format-nim/ct-print exists, so ct-print's half of this claim \
             cannot run; run the suite through `just test`"
        )
    })
}

fn run_ct_print(ct: &Path) -> Output {
    run_ct_print_mode("--events", ct)
}

fn run_ct_print_mode(mode: &str, ct: &Path) -> Output {
    let out = Command::new(ct_print()).arg(mode).arg(ct).output().expect("run ct-print");
    eprintln!(
        "ct-print {mode} {} (exit {:?}):\n{}{}",
        ct.display(),
        out.status.code(),
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
    out
}

/// The thread events `ct-print --events` printed.
fn printed_events(stdout: &[u8]) -> Vec<serde_json::Value> {
    String::from_utf8_lossy(stdout)
        .lines()
        .filter_map(|l| serde_json::from_str::<serde_json::Value>(l).ok())
        .filter(|v| v["kind"] == "thread_event")
        .collect()
}

fn base64(bytes: &[u8]) -> String {
    const A: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for chunk in bytes.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
        let n = (u32::from(b[0]) << 16) | (u32::from(b[1]) << 8) | u32::from(b[2]);
        for i in 0..4 {
            if i <= chunk.len() {
                out.push(A[((n >> (18 - 6 * i)) & 63) as usize] as char);
            } else {
                out.push('=');
            }
        }
    }
    out
}

/// One printed thread event, as `(type, geid, tick, size, payload base64)`.
fn event_fields(v: &serde_json::Value) -> (u64, u64, u64, u64, String) {
    (
        v["event_type_id"].as_u64().unwrap(),
        v["geid"].as_u64().unwrap(),
        v["tick"].as_u64().unwrap(),
        v["size"].as_u64().unwrap(),
        v["payload"]["b64"].as_str().unwrap().to_string(),
    )
}

/// The three readers, each with the `flags_ext` bits it implements.
struct Readers {
    rust: u32,
    nim: u32,
    ct_print: u32,
}

/// Each reader's mask: the bits among 0, 1 and 2 whose one-bit header it
/// reads. `ct-print` is probed with a bundle whose stream holds the ordinary
/// event only, so that it answers for the header alone.
fn probe(dir: &Path) -> Readers {
    let mut r = Readers {
        rust: 0,
        nim: 0,
        ct_print: 0,
    };
    for bit in [BIT_0, BIT_1, BIT_2] {
        let meta = meta_dat(bit);
        if decode_meta_dat(&meta).is_ok() {
            r.rust |= bit;
        }
        if MetaDatReader::parse(&meta).is_ok() {
            r.nim |= bit;
        }
        if run_ct_print(&container(dir, &format!("probe-{bit}"), bit, &ordinary_event()))
            .status
            .success()
        {
            r.ct_print |= bit;
        }
    }
    eprintln!(
        "flags_ext masks: rust decode_meta_dat {:#x}, nim readMetaDat {:#x}, ct-print {:#x}",
        r.rust, r.nim, r.ct_print
    );
    for (reader, mask) in [("rust", r.rust), ("nim", r.nim), ("ct-print", r.ct_print)] {
        assert_eq!(mask & BIT_0, BIT_0, "{reader} does not read bit 0, which every reader implements");
        assert_eq!(mask & BIT_2, 0, "{reader} reads bit 2, which none implements");
    }
    r
}

fn names_the_bits(message: &str, refused: u32) -> bool {
    message.contains(&format!("0x{refused:08x}")) && (message.contains("flags_ext") || message.contains("extended flag"))
}

/// The Rust decoder: (a) or (b) for the header `ct` declares, `ext`.
fn rust_reads_or_refuses(ct: &Path, ext: u32, mask: u32) {
    let refused = ext & !mask;
    let decoded = decode_meta_dat(&meta_dat_of(ct));
    if refused != 0 {
        let Err(e) = decoded else {
            panic!("rust: decode_meta_dat read flags_ext {ext:#x}, but implements {mask:#x} only");
        };
        eprintln!("rust decode_meta_dat refused: {e}");
        assert!(names_the_bits(&e, refused), "rust: the refusal does not name {refused:#010x}: {e}");
    } else {
        let m = decoded.unwrap_or_else(|e| panic!("rust: decode_meta_dat refused flags_ext {ext:#x}: {e}"));
        assert_eq!(m.ext_flags, ext);
        assert!(m.blocks.mcr.is_some(), "rust: the MCR block was not read");
    }
}

/// The Nim decoder: (a) or (b) for the header `ct` declares, `ext`.
fn nim_reads_or_refuses(ct: &Path, ext: u32, mask: u32) {
    let refused = ext & !mask;
    let parsed = MetaDatReader::parse(&meta_dat_of(ct));
    if refused != 0 {
        let Err(e) = parsed else {
            panic!("nim: readMetaDat read flags_ext {ext:#x}, but implements {mask:#x} only");
        };
        let e = e.to_string();
        eprintln!("nim readMetaDat refused: {e}");
        assert!(names_the_bits(&e, refused), "nim: the refusal does not name {refused:#010x}: {e}");
    } else {
        let m = parsed.unwrap_or_else(|e| panic!("nim: readMetaDat refused flags_ext {ext:#x}: {e}"));
        assert_eq!((m.program(), m.recorder_id()), ("/synthetic/program", "mcr"));
    }
}

/// `ct-print` refuses `ct`, naming `refused` and nothing it would have met
/// walking a stream, and prints no event.
fn ct_print_refuses(ct: &Path, refused: u32) {
    let out = run_ct_print(ct);
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(!out.status.success(), "ct-print exited 0 on {}", ct.display());
    assert!(
        names_the_bits(&stderr, refused),
        "ct-print: the refusal does not name {refused:#010x}: {stderr}"
    );
    assert!(
        !stderr.contains("event size"),
        "ct-print walked the stream of a refused container: {stderr}"
    );
    assert!(printed_events(&out.stdout).is_empty(), "ct-print printed events of a refused container");
}

/// `ct-print` on a container declaring `ext` whose stream is [type 141 at
/// geid 10, the ordinary event at 12]: (a), or (b) the expansion.
fn ct_print_reads_or_refuses(ct: &Path, ext: u32, mask: u32) {
    let refused = ext & !mask;
    if refused != 0 {
        ct_print_refuses(ct, refused);
        return;
    }
    let out = run_ct_print(ct);
    assert!(out.status.success(), "ct-print refused flags_ext {ext:#x}, which it implements");
    let events: Vec<_> = printed_events(&out.stdout).iter().map(event_fields).collect();
    assert_eq!(
        events,
        vec![
            (1, G, T, 56, base64(&acquire_payload())),
            (2, G + 1, T + 1, 46, base64(&release_payload())),
            (0, G + 2, T + 2, 34, base64(&ORDINARY_PAYLOAD)),
        ],
        "ct-print: the stored event is not expanded into its acquire and release"
    );
    let full = run_ct_print_mode("--full", ct);
    let document: serde_json::Value = serde_json::from_slice(&full.stdout).expect("ct-print --full prints one JSON document");
    assert_eq!(
        document["counts"]["thread_events"].as_u64(),
        Some(3),
        "ct-print: the stored event does not count as two thread events"
    );
}

/// Bit 1: each reader reads the recording if it implements the bit, and
/// otherwise refuses it naming the bit (the pinned readers: `0x00000002`),
/// reading no stream.
#[test]
fn a_recording_declaring_bit_1_is_read_or_refused_by_name() {
    let _g = nim_lock();
    let dir = tempfile::tempdir().unwrap();
    let r = probe(dir.path());
    let declared = container(dir.path(), "declared", BIT_1, &s1_stream());
    rust_reads_or_refuses(&declared, BIT_1, r.rust);
    nim_reads_or_refuses(&declared, BIT_1, r.nim);
    ct_print_reads_or_refuses(&declared, BIT_1, r.ct_print);

    // The same with a corrupt event after the two: refused without walking,
    // or, read, failing on the corrupt event.
    let corrupt = container(dir.path(), "declared-corrupt", BIT_1, &s1_stream_then_corrupt());
    if BIT_1 & !r.ct_print != 0 {
        ct_print_refuses(&corrupt, BIT_1 & !r.ct_print);
    } else {
        let out = run_ct_print(&corrupt);
        let stderr = String::from_utf8_lossy(&out.stderr);
        assert!(
            !out.status.success() && stderr.contains("event size"),
            "ct-print reads bit 1 but did not fail on the corrupt event: {stderr}"
        );
    }
}

/// Bit 1 beside the unimplemented bit 2 is refused by every reader, naming the
/// bits it lacks (bit 2 at least), before any stream is read: the stream's
/// corrupt last event is never reached.
#[test]
fn bit_1_beside_an_unimplemented_bit_is_refused_by_name_without_walking() {
    let _g = nim_lock();
    let dir = tempfile::tempdir().unwrap();
    let r = probe(dir.path());
    let ext = BIT_1 | BIT_2;
    let ct = container(dir.path(), "unimplemented", ext, &s1_stream_then_corrupt());
    rust_reads_or_refuses(&ct, ext, r.rust);
    nim_reads_or_refuses(&ct, ext, r.nim);
    ct_print_refuses(&ct, ext & !r.ct_print);
}

/// A `ct-print` that implements bit 1 refuses a type-141 event in a recording
/// that does not declare the bit, naming the event type and `flags_ext`, and
/// one whose size is not 64, naming the event type and the size. One that does
/// not implement the bit knows no type 141: it refuses the declaring header.
#[test]
fn a_stored_event_undeclared_or_of_another_size_is_refused() {
    let _g = nim_lock();
    let dir = tempfile::tempdir().unwrap();
    let r = probe(dir.path());
    let short = container(dir.path(), "short", BIT_1, &short_s1_stream());
    if r.ct_print & BIT_1 == 0 {
        ct_print_refuses(&short, BIT_1);
        return;
    }
    let undeclared = container(dir.path(), "undeclared", 0, &s1_stream());
    for (ct, names) in [(&undeclared, "flags_ext bit 1"), (&short, "size 63")] {
        let out = run_ct_print(ct);
        let stderr = String::from_utf8_lossy(&out.stderr);
        assert!(!out.status.success(), "ct-print read a type-141 event it must refuse: {}", ct.display());
        assert!(
            stderr.contains("141") && stderr.contains(names),
            "ct-print: the refusal does not name type 141 and {names}: {stderr}"
        );
        assert!(printed_events(&out.stdout).is_empty(), "ct-print printed events of {}", ct.display());
    }
}

/// The controls: with `flags_ext = 0` every reader reads the same header, and
/// `ct-print` walks the stream, reaching a corrupt event when there is one.
#[test]
fn without_the_bit_the_same_header_is_read_and_the_stream_walked() {
    let _g = nim_lock();
    // The encoder the expected payloads are spelled with (RFC 4648 vectors).
    for (raw, b64) in [(&b"f"[..], "Zg=="), (b"fo", "Zm8="), (b"foo", "Zm9v"), (b"foobar", "Zm9vYmFy")] {
        assert_eq!(base64(raw), b64);
    }
    let dir = tempfile::tempdir().unwrap();
    let ct = container(dir.path(), "plain", 0, &ordinary_event());
    let meta = meta_dat_of(&ct);
    assert_eq!(meta, meta_dat(0));
    assert_eq!(meta[..8], meta_dat(BIT_1)[..8], "only flags_ext differs from the declaring header");
    assert_eq!(meta[12..], meta_dat(BIT_1)[12..], "only flags_ext differs from the declaring header");
    rust_reads_or_refuses(&ct, 0, 0);
    nim_reads_or_refuses(&ct, 0, 0);

    let out = run_ct_print(&ct);
    assert!(out.status.success(), "ct-print refused a container with flags_ext 0");
    let events: Vec<_> = printed_events(&out.stdout).iter().map(event_fields).collect();
    assert_eq!(events, vec![(0, G + 2, T + 2, 34, base64(&ORDINARY_PAYLOAD))]);

    let corrupt = container(dir.path(), "plain-corrupt", 0, &[ordinary_event(), corrupt_event()].concat());
    let out = run_ct_print(&corrupt);
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(!out.status.success(), "ct-print read a stream whose last event runs past its end");
    assert!(stderr.contains("event size"), "ct-print did not reach the corrupt event: {stderr}");
}
