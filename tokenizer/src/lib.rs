//! Byte-pair encoding over bytes.
//!
//! The vocabulary starts as the 256 byte values. Training repeatedly finds the most frequent adjacent pair
//! of tokens and replaces it with a new token; the list of those merges, in order, is the tokenizer.
//! Encoding applies the merges to new text in the same order.
//!
//! Text is first cut into words (a run of whitespace followed by a run of non-whitespace) and merges never
//! cross a word boundary. That keeps training fast (each distinct word is processed once, weighted by its
//! count) and makes encoding cacheable per word.

use std::collections::HashMap;
use std::os::raw::{c_char, c_int};
use std::sync::Mutex;

/// Cut bytes into words: optional leading whitespace, then non-whitespace. A trailing run of whitespace
/// is a word of its own. Concatenating the pieces gives back the input.
pub fn words(bytes: &[u8]) -> Vec<&[u8]> {
    let mut out = Vec::new();
    let (mut start, mut i) = (0, 0);
    while i < bytes.len() {
        while i < bytes.len() && bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        while i < bytes.len() && !bytes[i].is_ascii_whitespace() {
            i += 1;
        }
        out.push(&bytes[start..i]);
        start = i;
    }
    out
}

pub struct Tokenizer {
    /// merges[i] = (left, right): token 256 + i is the concatenation of those two tokens.
    pub merges: Vec<(u32, u32)>,
    rank: HashMap<(u32, u32), u32>,
    bytes_of: Vec<Vec<u8>>,
    cache: Mutex<HashMap<Vec<u8>, Vec<u32>>>,
}

impl Tokenizer {
    pub fn new(merges: Vec<(u32, u32)>) -> Result<Tokenizer, String> {
        let mut bytes_of: Vec<Vec<u8>> = (0..=255u8).map(|b| vec![b]).collect();
        let mut rank = HashMap::new();
        for (i, &(a, b)) in merges.iter().enumerate() {
            let id = 256 + i as u32;
            if a >= id || b >= id {
                return Err(format!("merge {} refers to token {} which does not exist yet", i, a.max(b)));
            }
            if rank.insert((a, b), i as u32).is_some() {
                return Err(format!("merge {} repeats the pair ({}, {})", i, a, b));
            }
            let mut joined = bytes_of[a as usize].clone();
            joined.extend_from_slice(&bytes_of[b as usize]);
            bytes_of.push(joined);
        }
        Ok(Tokenizer { merges, rank, bytes_of, cache: Mutex::new(HashMap::new()) })
    }

    pub fn vocab_size(&self) -> usize {
        256 + self.merges.len()
    }

    /// Learn `count` merges from a corpus. Ties between equally frequent pairs go to the smaller pair, so
    /// training is deterministic.
    pub fn train(corpus: &[u8], count: usize) -> Tokenizer {
        let mut frequency: HashMap<&[u8], u64> = HashMap::new();
        for w in words(corpus) {
            *frequency.entry(w).or_insert(0) += 1;
        }
        let mut items: Vec<(Vec<u32>, u64)> = frequency.into_iter().map(|(w, n)| (w.iter().map(|b| *b as u32).collect(), n)).collect();
        items.sort();                                       // a fixed order, so that ties cannot depend on hash order
        let mut merges = Vec::new();
        for step in 0..count {
            let mut pairs: HashMap<(u32, u32), u64> = HashMap::new();
            for (tokens, n) in &items {
                for pair in tokens.windows(2) {
                    *pairs.entry((pair[0], pair[1])).or_insert(0) += n;
                }
            }
            let Some((&best, _)) = pairs.iter().max_by(|a, b| a.1.cmp(b.1).then(b.0.cmp(a.0))) else { break };
            let id = 256 + step as u32;
            for (tokens, _) in &mut items {
                merge_in_place(tokens, best, id);
            }
            merges.push(best);
        }
        Tokenizer::new(merges).expect("training produces valid merges")
    }

    fn encode_word(&self, word: &[u8]) -> Vec<u32> {
        if let Some(hit) = self.cache.lock().unwrap().get(word) {
            return hit.clone();
        }
        let mut tokens: Vec<u32> = word.iter().map(|b| *b as u32).collect();
        loop {
            // the pair that was learned earliest goes first, exactly as in training
            let best = tokens.windows(2).filter_map(|p| self.rank.get(&(p[0], p[1])).map(|r| (*r, (p[0], p[1])))).min();
            let Some((rank, pair)) = best else { break };
            merge_in_place(&mut tokens, pair, 256 + rank);
        }
        let mut cache = self.cache.lock().unwrap();
        if cache.len() < 100_000 {
            cache.insert(word.to_vec(), tokens.clone());
        }
        tokens
    }

    pub fn encode(&self, text: &[u8]) -> Vec<u32> {
        words(text).into_iter().flat_map(|w| self.encode_word(w)).collect()
    }

    pub fn count(&self, text: &[u8]) -> usize {
        words(text).into_iter().map(|w| self.encode_word(w).len()).sum()
    }

    pub fn decode(&self, ids: &[u32]) -> Option<Vec<u8>> {
        let mut out = Vec::new();
        for id in ids {
            out.extend_from_slice(self.bytes_of.get(*id as usize)?);
        }
        Some(out)
    }

    /// One merge per line: the two token ids it joins.
    pub fn to_text(&self) -> String {
        let mut s = String::from("bpetok 1\n");
        for (a, b) in &self.merges {
            s.push_str(&format!("{a} {b}\n"));
        }
        s
    }

    pub fn from_text(text: &str) -> Result<Tokenizer, String> {
        let mut lines = text.lines();
        if lines.next() != Some("bpetok 1") {
            return Err("not a bpetok merges file (missing header)".into());
        }
        let mut merges = Vec::new();
        for (i, line) in lines.enumerate() {
            let mut fields = line.split_whitespace();
            let parse = |f: Option<&str>| f.and_then(|x| x.parse::<u32>().ok()).ok_or(format!("line {}: expected two token ids", i + 2));
            let (a, b) = (parse(fields.next())?, parse(fields.next())?);
            if fields.next().is_some() {
                return Err(format!("line {}: expected two token ids", i + 2));
            }
            merges.push((a, b));
        }
        Tokenizer::new(merges)
    }
}

fn merge_in_place(tokens: &mut Vec<u32>, pair: (u32, u32), id: u32) {
    let (mut read, mut write) = (0, 0);
    while read < tokens.len() {
        if read + 1 < tokens.len() && tokens[read] == pair.0 && tokens[read + 1] == pair.1 {
            tokens[write] = id;
            read += 2;
        } else {
            tokens[write] = tokens[read];
            read += 1;
        }
        write += 1;
    }
    tokens.truncate(write);
}

// ---- C interface --------------------------------------------------------------------------------------

#[allow(non_camel_case_types)]
pub struct tok(Tokenizer);

unsafe fn slice<'a>(ptr: *const c_char, len: usize) -> &'a [u8] {
    if ptr.is_null() || len == 0 { &[] } else { std::slice::from_raw_parts(ptr as *const u8, len) }
}

/// # Safety
/// `path` must be a NUL-terminated string.
#[no_mangle]
pub unsafe extern "C" fn tok_load(path: *const c_char) -> *mut tok {
    if path.is_null() {
        return std::ptr::null_mut();
    }
    let Ok(path) = std::ffi::CStr::from_ptr(path).to_str() else { return std::ptr::null_mut() };
    match std::fs::read_to_string(path).map_err(|e| e.to_string()).and_then(|text| Tokenizer::from_text(&text)) {
        Ok(t) => Box::into_raw(Box::new(tok(t))),
        Err(_) => std::ptr::null_mut(),
    }
}

/// # Safety
/// `t` must come from `tok_load` and must not be used afterwards.
#[no_mangle]
pub unsafe extern "C" fn tok_free(t: *mut tok) {
    if !t.is_null() {
        drop(Box::from_raw(t));
    }
}

/// # Safety
/// `t` must be valid.
#[no_mangle]
pub unsafe extern "C" fn tok_vocab_size(t: *const tok) -> c_int {
    (*t).0.vocab_size() as c_int
}

/// # Safety
/// `t` must be valid; `text` must point to `len` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn tok_count(t: *const tok, text: *const c_char, len: usize) -> c_int {
    (*t).0.count(slice(text, len)) as c_int
}

/// # Safety
/// `t` must be valid; `text` must point to `len` readable bytes; `out` must have room for `cap` ids.
#[no_mangle]
pub unsafe extern "C" fn tok_encode(t: *const tok, text: *const c_char, len: usize, out: *mut u32, cap: usize) -> c_int {
    let ids = (*t).0.encode(slice(text, len));
    for (i, id) in ids.iter().take(cap).enumerate() {
        *out.add(i) = *id;
    }
    ids.len() as c_int
}

/// # Safety
/// `t` must be valid; `ids` must point to `n` ids; `out` must have room for `cap` bytes.
#[no_mangle]
pub unsafe extern "C" fn tok_decode(t: *const tok, ids: *const u32, n: usize, out: *mut c_char, cap: usize) -> c_int {
    let ids = if ids.is_null() || n == 0 { &[] } else { std::slice::from_raw_parts(ids, n) };
    match (*t).0.decode(ids) {
        Some(bytes) => {
            std::ptr::copy_nonoverlapping(bytes.as_ptr(), out as *mut u8, bytes.len().min(cap));
            bytes.len() as c_int
        }
        None => -1,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const CORPUS: &str = "the cat sat on the mat. the cat ate the rat. that cat is fat. the mat is flat. ";

    #[test]
    fn words_concatenate_back_to_the_input() {
        for text in ["", " ", "a", "  a  b\n\tc  ", "no-space", "trailing   ", "\n\nx"] {
            let joined: Vec<u8> = words(text.as_bytes()).concat();
            assert_eq!(joined, text.as_bytes());
        }
        assert_eq!(words(b"hi  there you "), vec![&b"hi"[..], b"  there", b" you", b" "]);
    }

    #[test]
    fn the_first_merge_is_the_most_frequent_pair() {
        let t = Tokenizer::train(CORPUS.repeat(3).as_bytes(), 1);
        // "at" occurs in cat, sat, mat, rat, that, fat, flat: more often than any other pair
        assert_eq!(t.merges, vec![(b'a' as u32, b't' as u32)]);
    }

    #[test]
    fn encoding_round_trips_any_bytes() {
        let t = Tokenizer::train(CORPUS.repeat(5).as_bytes(), 40);
        for text in [CORPUS, "", "unseen wörds 日本語 😀", "\x00\x01\u{ff}", "   ", "thethethe cat"] {
            assert_eq!(t.decode(&t.encode(text.as_bytes())).unwrap(), text.as_bytes());
        }
        let raw: Vec<u8> = (0..=255).collect();
        assert_eq!(t.decode(&t.encode(&raw)).unwrap(), raw);
    }

    #[test]
    fn training_compresses_and_count_equals_encode_length() {
        let corpus = CORPUS.repeat(5);
        let t = Tokenizer::train(corpus.as_bytes(), 40);
        let ids = t.encode(corpus.as_bytes());
        assert!(ids.len() * 2 < corpus.len());
        assert_eq!(t.count(corpus.as_bytes()), ids.len());
        assert_eq!(t.vocab_size(), 256 + t.merges.len());
        assert!(ids.iter().all(|id| (*id as usize) < t.vocab_size()));
    }

    #[test]
    fn merges_do_not_cross_word_boundaries() {
        let t = Tokenizer::train(b"ab ab ab ab ba ba", 10);
        for (i, _) in t.merges.iter().enumerate() {
            let bytes = &t.bytes_of[256 + i];
            assert!(!bytes[1..].contains(&b' '), "token {:?} has a space after its first byte", String::from_utf8_lossy(bytes));
        }
    }

    #[test]
    fn training_is_deterministic_and_stops_when_nothing_is_left_to_merge() {
        let a = Tokenizer::train(CORPUS.as_bytes(), 30);
        let b = Tokenizer::train(CORPUS.as_bytes(), 30);
        assert_eq!(a.merges, b.merges);
        let tiny = Tokenizer::train(b"ab", 50);
        assert_eq!(tiny.merges.len(), 1);
        assert_eq!(Tokenizer::train(b"", 5).merges.len(), 0);
    }

    #[test]
    fn earlier_merges_take_priority_when_encoding() {
        // merges: (a,b) -> 256, then (256,c) -> 257. "abc" must become one token, "bc" stays two bytes.
        let t = Tokenizer::new(vec![(97, 98), (256, 99)]).unwrap();
        assert_eq!(t.encode(b"abc"), vec![257]);
        assert_eq!(t.encode(b"bc"), vec![98, 99]);
        assert_eq!(t.encode(b"abab"), vec![256, 256]);
        assert_eq!(t.encode(b"aabc"), vec![97, 257]);
    }

    #[test]
    fn save_and_load() {
        let t = Tokenizer::train(CORPUS.repeat(4).as_bytes(), 25);
        let again = Tokenizer::from_text(&t.to_text()).unwrap();
        assert_eq!(again.merges, t.merges);
        assert_eq!(again.encode(CORPUS.as_bytes()), t.encode(CORPUS.as_bytes()));
    }

    #[test]
    fn malformed_files_are_rejected_with_a_reason() {
        assert!(Tokenizer::from_text("97 98\n").err().unwrap().contains("header"));
        assert!(Tokenizer::from_text("bpetok 1\n97\n").err().unwrap().contains("line 2"));
        assert!(Tokenizer::from_text("bpetok 1\n97 98 99\n").err().unwrap().contains("two token ids"));
        assert!(Tokenizer::from_text("bpetok 1\n97 300\n").err().unwrap().contains("does not exist yet"));
        assert!(Tokenizer::from_text("bpetok 1\n97 98\n97 98\n").err().unwrap().contains("repeats"));
        assert!(Tokenizer::new(vec![]).unwrap().decode(&[256]).is_none());
    }

    #[test]
    fn c_interface() {
        let path = std::env::temp_dir().join("bpetok_test_merges.txt");
        std::fs::write(&path, Tokenizer::train(CORPUS.repeat(4).as_bytes(), 20).to_text()).unwrap();
        let cpath = std::ffi::CString::new(path.to_str().unwrap()).unwrap();
        unsafe {
            let t = tok_load(cpath.as_ptr());
            assert!(!t.is_null());
            assert_eq!(tok_vocab_size(t), 276);
            let text = "the cat sat";
            let n = tok_count(t, text.as_ptr() as *const c_char, text.len());
            let mut ids = [0u32; 32];
            assert_eq!(tok_encode(t, text.as_ptr() as *const c_char, text.len(), ids.as_mut_ptr(), 32), n);
            assert_eq!(tok_encode(t, text.as_ptr() as *const c_char, text.len(), ids.as_mut_ptr(), 1), n);       // the full count even when the buffer is short
            let mut out = [0u8; 64];
            let bytes = tok_decode(t, ids.as_ptr(), n as usize, out.as_mut_ptr() as *mut c_char, 64);
            assert_eq!(&out[..bytes as usize], text.as_bytes());
            assert_eq!(tok_decode(t, [9999u32].as_ptr(), 1, out.as_mut_ptr() as *mut c_char, 64), -1);
            assert_eq!(tok_count(t, std::ptr::null(), 0), 0);
            tok_free(t);
            let missing = std::ffi::CString::new("/nonexistent/merges.txt").unwrap();
            assert!(tok_load(missing.as_ptr()).is_null());
        }
    }
}
