//! Native acceleration for beautyWard.
//!
//! The Python TUI stays in charge of UI and I/O (Textual, `bw` subprocesses,
//! HTTP).  This extension only holds hot CPU loops:
//!
//! * fuzzy matching and batch search/filtering (`SearchIndex`)
//! * password weakness + local health analysis (`analyze_health`)
//! * TOTP generation (RFC 6238) and password-strength estimation
//!
//! If the extension is not built, beautyward falls back to the pure-Python
//! implementations automatically.

use std::collections::{HashMap, HashSet};

use chrono::{Datelike, NaiveDate, NaiveTime};
use hmac::{Hmac, Mac};
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyDict, PyList, PyModule, PyTuple, PyTupleMethods};
use sha1::Sha1;
use sha2::{Sha256, Sha512};

// ----------------------------------------------------------------- helpers

fn attr_string(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<String> {
    obj.getattr(name)?.extract::<String>()
}

/// Read a string-ish attribute and apply Python's `str.casefold()` so the
/// result is byte-for-byte compatible with the existing Python search code.
fn attr_fold(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<String> {
    let value = obj.getattr(name)?;
    if value.is_none() {
        return Ok(String::new());
    }
    value.call_method0("casefold")?.extract::<String>()
}

fn attr_bool(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<bool> {
    obj.getattr(name)?.is_truthy()
}

fn fold_list(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<Vec<String>> {
    let value = obj.getattr(name)?;
    if value.is_none() {
        return Ok(Vec::new());
    }
    let mut out = Vec::new();
    for item in value.try_iter()? {
        let item = item?;
        out.push(item.call_method0("casefold")?.extract::<String>()?);
    }
    Ok(out)
}

fn health_set(
    health_ids: Option<&Bound<'_, PyDict>>,
    key: &str,
) -> PyResult<HashSet<String>> {
    let mut out = HashSet::new();
    let Some(dict) = health_ids else {
        return Ok(out);
    };
    let Some(value) = dict.get_item(key)? else {
        return Ok(out);
    };
    if value.is_none() {
        return Ok(out);
    }
    for item in value.try_iter()? {
        out.insert(item?.extract::<String>()?);
    }
    Ok(out)
}

fn fuzzy_subsequence_inner(needle: &str, haystack: &str) -> bool {
    if needle.is_empty() {
        return true;
    }
    let mut hay = haystack.chars();
    needle.chars().all(|ch| hay.any(|h| h == ch))
}

fn fuzzy_match_inner(needle: &str, haystack: &str) -> i64 {
    if needle.is_empty() {
        return 1;
    }
    if let Some(pos) = haystack.find(needle) {
        return if pos == 0 { 100 } else { 60 };
    }
    let hay: Vec<char> = haystack.chars().collect();
    let mut pos: i64 = -1;
    let mut score: i64 = 0;
    let mut run: i64 = 0;
    for ch in needle.chars() {
        let start = if pos < 0 { 0 } else { (pos + 1) as usize };
        let Some(rel) = hay[start..].iter().position(|&h| h == ch) else {
            return 0;
        };
        let found = (start + rel) as i64;
        if pos >= 0 && found == pos + 1 {
            run += 1;
            score += 4 + run * 2;
        } else {
            run = 0;
            score += 1;
        }
        pos = found;
    }
    score
}

// ------------------------------------------------------------- SearchIndex

#[derive(Debug)]
struct IndexedItem {
    name: String,
    type_label: String,
    username: String,
    folder: String,
    folder_id: String,
    notes: String,
    uris: Vec<String>,
    host: String,
    blob: String,
    favorite: bool,
    has_totp: bool,
    has_password: bool,
    has_notes: bool,
    reprompt: bool,
    has_folder: bool,
    has_url: bool,
    has_attachments: bool,
    has_history: bool,
    has_fields: bool,
    deleted: bool,
    archived: bool,
    health_mask: u8,
}

const HEALTH_REUSED: u8 = 1;
const HEALTH_WEAK: u8 = 2;
const HEALTH_OLD: u8 = 4;
const HEALTH_NO2FA: u8 = 8;
const HEALTH_HTTP: u8 = 16;

// Bit layout of the pre-computed flag mask returned by `Item.native_fields()`.
const FLAG_FAVORITE: u32 = 1 << 0;
const FLAG_TOTP: u32 = 1 << 1;
const FLAG_PASSWORD: u32 = 1 << 2;
const FLAG_NOTES: u32 = 1 << 3;
const FLAG_REPROMPT: u32 = 1 << 4;
const FLAG_FOLDER: u32 = 1 << 5;
const FLAG_URL: u32 = 1 << 6;
const FLAG_ATTACHMENTS: u32 = 1 << 7;
const FLAG_HISTORY: u32 = 1 << 8;
const FLAG_FIELDS: u32 = 1 << 9;
const FLAG_DELETED: u32 = 1 << 10;
const FLAG_ARCHIVED: u32 = 1 << 11;

fn type_alias(value: &str) -> Option<&'static str> {
    match value {
        "login" | "logins" => Some("login"),
        "note" | "notes" | "secure note" | "securenote" => Some("secure note"),
        "card" | "cards" => Some("card"),
        "identity" | "identities" | "ident" | "id" => Some("identity"),
        _ => None,
    }
}

fn health_alias(value: &str) -> Option<u8> {
    match value {
        "reused" | "repeated" => Some(HEALTH_REUSED),
        "weak" => Some(HEALTH_WEAK),
        "old" => Some(HEALTH_OLD),
        "no2fa" | "missing2fa" | "2fa" => Some(HEALTH_NO2FA),
        "http" | "insecure" => Some(HEALTH_HTTP),
        _ => None,
    }
}

impl IndexedItem {
    fn match_term(&self, field: &str, value: &str, fuzzy: bool) -> bool {
        match field {
            "text" => {
                if fuzzy {
                    fuzzy_subsequence_inner(value, &self.blob)
                } else {
                    self.blob.contains(value)
                }
            }
            "name" => {
                if fuzzy {
                    fuzzy_subsequence_inner(value, &self.name)
                } else {
                    self.name.contains(value)
                }
            }
            "user" => {
                if fuzzy {
                    fuzzy_subsequence_inner(value, &self.username)
                } else {
                    self.username.contains(value)
                }
            }
            "notes" => {
                if fuzzy {
                    fuzzy_subsequence_inner(value, &self.notes)
                } else {
                    self.notes.contains(value)
                }
            }
            "url" => {
                self.host.contains(value) || self.uris.iter().any(|u| u.contains(value))
            }
            "folder" => {
                self.folder.contains(value) || self.folder_id.contains(value)
            }
            "type" => {
                let wanted = type_alias(value).unwrap_or(value);
                self.type_label == wanted
            }
            "has" => match value {
                "totp" | "2fa" => self.has_totp,
                "password" | "pass" => self.has_password,
                "notes" => self.has_notes,
                "reprompt" => self.reprompt,
                "folder" => self.has_folder,
                "url" | "uri" => self.has_url,
                "favorite" | "fav" => self.favorite,
                "attachment" | "attachments" => self.has_attachments,
                "history" | "passwordhistory" | "archived-passwords" => {
                    self.has_history
                }
                "fields" => self.has_fields,
                _ => false,
            },
            "is" => match value {
                "favorite" | "fav" => self.favorite,
                "deleted" | "trash" | "trashed" => self.deleted,
                "archived" | "archive" | "archiveditem" => self.archived,
                other => {
                    if let Some(wanted) = type_alias(other) {
                        self.type_label == wanted
                    } else if let Some(bit) = health_alias(other) {
                        self.health_mask & bit != 0
                    } else {
                        false
                    }
                }
            },
            _ => false,
        }
    }
}

/// Pre-extracted, lower-cased item index for fast repeated filtering.
#[pyclass(frozen)]
struct SearchIndex {
    items: Vec<IndexedItem>,
}

#[pymethods]
impl SearchIndex {
    #[new]
    #[pyo3(signature = (items, health_ids=None))]
    fn new(
        items: &Bound<'_, PyAny>,
        health_ids: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<Self> {
        let reused = health_set(health_ids, "reused")?;
        let weak = health_set(health_ids, "weak")?;
        let old = health_set(health_ids, "old")?;
        let no2fa = health_set(health_ids, "no2fa")?;
        let http = health_set(health_ids, "http")?;

        let mask_for = |item_id: &str| -> u8 {
            let mut mask = 0u8;
            if reused.contains(item_id) {
                mask |= HEALTH_REUSED;
            }
            if weak.contains(item_id) {
                mask |= HEALTH_WEAK;
            }
            if old.contains(item_id) {
                mask |= HEALTH_OLD;
            }
            if no2fa.contains(item_id) {
                mask |= HEALTH_NO2FA;
            }
            if http.contains(item_id) {
                mask |= HEALTH_HTTP;
            }
            mask
        };

        let mut out = Vec::new();
        for obj in items.try_iter()? {
            let obj = obj?;

            // Fast path: Item.native_fields() returns the already casefolded
            // strings and truthiness flags as one cached Python tuple.  This
            // avoids dozens of attribute lookups / casefold calls per item.
            if let Ok(native) = obj.call_method0("native_fields") {
                let tuple = native.cast::<PyTuple>()?;
                let vals = tuple.as_slice();
                if vals.len() != 11 {
                    return Err(pyo3::exceptions::PyValueError::new_err(
                        "Item.native_fields() returned an unexpected tuple",
                    ));
                }
                let item_id: String = vals[0].extract()?;
                let mut uris = Vec::new();
                for u in vals[7].try_iter()? {
                    uris.push(u?.extract::<String>()?);
                }
                let flags: u32 = vals[10].extract()?;
                let mask = mask_for(&item_id);
                out.push(IndexedItem {
                    name: vals[1].extract()?,
                    type_label: vals[2].extract()?,
                    username: vals[3].extract()?,
                    folder: vals[4].extract()?,
                    folder_id: vals[5].extract()?,
                    notes: vals[6].extract()?,
                    uris,
                    host: vals[8].extract()?,
                    blob: vals[9].extract()?,
                    favorite: flags & FLAG_FAVORITE != 0,
                    has_totp: flags & FLAG_TOTP != 0,
                    has_password: flags & FLAG_PASSWORD != 0,
                    has_notes: flags & FLAG_NOTES != 0,
                    reprompt: flags & FLAG_REPROMPT != 0,
                    has_folder: flags & FLAG_FOLDER != 0,
                    has_url: flags & FLAG_URL != 0,
                    has_attachments: flags & FLAG_ATTACHMENTS != 0,
                    has_history: flags & FLAG_HISTORY != 0,
                    has_fields: flags & FLAG_FIELDS != 0,
                    deleted: flags & FLAG_DELETED != 0,
                    archived: flags & FLAG_ARCHIVED != 0,
                    health_mask: mask,
                });
                continue;
            }

            let item_id = attr_string(&obj, "id")?;
            let folder_id_raw = obj.getattr("folder_id")?;
            let has_folder = folder_id_raw.is_truthy()?;
            let folder_id = if folder_id_raw.is_none() {
                String::new()
            } else {
                folder_id_raw.call_method0("casefold")?.extract::<String>()?
            };
            let uris = fold_list(&obj, "uris")?;
            let has_url = !uris.is_empty();
            let notes = attr_fold(&obj, "notes")?;
            let has_notes = !notes.is_empty();

            let type_obj = obj.getattr("type")?;
            let type_label = type_obj
                .getattr("label")?
                .call_method0("casefold")?
                .extract::<String>()?;
            let blob = obj
                .call_method0("search_blob")?
                .extract::<String>()?;
            let mask = mask_for(&item_id);

            out.push(IndexedItem {
                name: attr_fold(&obj, "name")?,
                type_label,
                username: attr_fold(&obj, "username")?,
                folder: attr_fold(&obj, "folder")?,
                folder_id,
                notes,
                uris,
                host: attr_fold(&obj, "host")?,
                blob,
                favorite: attr_bool(&obj, "favorite")?,
                has_totp: attr_bool(&obj, "totp")?,
                has_password: attr_bool(&obj, "password")?,
                has_notes,
                reprompt: attr_bool(&obj, "reprompt")?,
                has_folder,
                has_url,
                has_attachments: attr_bool(&obj, "attachments")?,
                has_history: attr_bool(&obj, "password_history")?,
                has_fields: attr_bool(&obj, "fields")?,
                deleted: attr_bool(&obj, "deleted_date")?,
                archived: attr_bool(&obj, "archived_date")?,
                health_mask: mask,
            });
        }
        Ok(Self { items: out })
    }

    fn __len__(&self) -> usize {
        self.items.len()
    }

    /// Return indices of items matching all `(field, value, negated, fuzzy)`
    /// terms (the output of `search.parse_query`).
    fn filter(
        &self,
        py: Python<'_>,
        terms: Vec<(String, String, bool, bool)>,
    ) -> Vec<usize> {
        py.detach(|| {
            self.items
                .iter()
                .enumerate()
                .filter(|(_, item)| {
                    terms.iter().all(|(field, value, negated, fuzzy)| {
                        let matched = item.match_term(field, value, *fuzzy);
                        if *negated {
                            !matched
                        } else {
                            matched
                        }
                    })
                })
                .map(|(idx, _)| idx)
                .collect()
        })
    }

    /// Rank items for the quick-launch palette by a free-text `needle`
    /// (already stripped and casefolded by the caller).
    fn rank_text(&self, py: Python<'_>, needle: &str) -> Vec<usize> {
        let needle = needle.to_owned();
        py.detach(|| {
            let mut scored: Vec<(i64, usize)> = Vec::new();
            for (idx, item) in self.items.iter().enumerate() {
                let mut score = 0i64;
                if item.name.starts_with(&needle) {
                    score = 200;
                } else if item.name.contains(&needle) {
                    score = 150;
                } else if item.blob.contains(&needle) {
                    score = 100;
                } else if fuzzy_subsequence_inner(&needle, &item.name) {
                    score = 80;
                } else if fuzzy_subsequence_inner(&needle, &item.blob) {
                    score = 30;
                }
                if score != 0 {
                    scored.push((score, idx));
                }
            }
            scored.sort_by(|a, b| {
                b.0.cmp(&a.0)
                    .then_with(|| self.items[a.1].name.cmp(&self.items[b.1].name))
                    .then_with(|| a.1.cmp(&b.1))
            });
            scored.into_iter().map(|(_, idx)| idx).collect()
        })
    }

    /// Item indices sorted by `(not favorite, casefolded name)`.
    fn sort_by_key(&self, indices: Vec<usize>) -> Vec<usize> {
        let mut out = indices;
        out.sort_by(|&a, &b| {
            let ia = &self.items[a];
            let ib = &self.items[b];
            (!ia.favorite, &ia.name)
                .cmp(&(!ib.favorite, &ib.name))
                .then_with(|| a.cmp(&b))
        });
        out
    }
}

// ------------------------------------------------------------------ health

const COMMON_FRAGMENTS: &[&str] = &[
    "password",
    "passw0rd",
    "p@ssw0rd",
    "p4ssw0rd",
    "123456",
    "654321",
    "qwerty",
    "letmein",
    "welcome",
    "admin",
    "iloveyou",
    "abc123",
    "111111",
    "000000",
    "dragon",
    "monkey",
    "master",
    "login",
    "football",
    "sunshine",
    "princess",
    "trustno1",
];

const SEQUENCES: &[&str] = &[
    "0123", "1234", "2345", "3456", "4567", "5678", "6789", "7890", "abcd",
    "bcde", "cdef", "qwer", "wert", "asdf", "sdfg", "zxcv", "xcvb",
];

fn password_weakness_inner(password: &str) -> Option<&'static str> {
    if password.is_empty() {
        return None;
    }
    let length = password.chars().count();
    if length < 8 {
        // caller formats the ASCII reason suffix for the variable length
        return Some(if length < 8 { "very short" } else { "short" });
    }
    if length < 12 {
        return Some("short");
    }
    let low = password.to_ascii_lowercase();
    if COMMON_FRAGMENTS.iter().any(|f| low.contains(f)) {
        return Some("common password pattern");
    }
    if password.bytes().all(|b| b.is_ascii_digit()) {
        return Some("digits only");
    }
    // Count distinct chars only up to 5 - avoids allocating a HashSet per
    // password just to answer "are there <= 4 distinct characters?".
    let mut seen = ['\0'; 5];
    let mut seen_count = 0usize;
    for ch in password.chars() {
        if seen[..seen_count].contains(&ch) {
            continue;
        }
        if seen_count == seen.len() {
            break;
        }
        seen[seen_count] = ch;
        seen_count += 1;
    }
    if seen_count <= 4 {
        return Some("low variety");
    }
    if SEQUENCES.iter().any(|s| low.contains(s)) {
        return Some("predictable sequence");
    }
    None
}

fn password_weakness_reason(password: &str) -> Option<String> {
    let reason = password_weakness_inner(password)?;
    if reason == "very short" || reason == "short" {
        return Some(format!("{} ({} chars)", reason, password.chars().count()));
    }
    Some(reason.to_owned())
}

#[pyfunction]
fn password_weakness(password: &str) -> Option<String> {
    password_weakness_reason(password)
}

fn all_digits(value: &str) -> bool {
    !value.is_empty() && value.bytes().all(|b| b.is_ascii_digit())
}

fn parse_two_digits(value: &str) -> Option<u32> {
    if value.len() != 2 || !all_digits(value) {
        return None;
    }
    value.parse().ok()
}

/// Parse the date prefix accepted by Python's `datetime.fromisoformat`:
/// extended/basic calendar dates and extended/basic ISO week dates.
fn parse_date_prefix(value: &str) -> Option<(NaiveDate, usize)> {
    let bytes = value.as_bytes();
    if bytes.len() >= 10
        && all_digits(&value[..4])
        && bytes[4] == b'-'
        && bytes[7] == b'-'
        && all_digits(&value[5..7])
        && all_digits(&value[8..10])
    {
        let date = NaiveDate::parse_from_str(&value[..10], "%Y-%m-%d").ok()?;
        return Some((date, 10));
    }
    if bytes.len() >= 8 && all_digits(&value[..8]) {
        let date = NaiveDate::parse_from_str(&value[..8], "%Y%m%d").ok()?;
        return Some((date, 8));
    }
    // Extended ISO week date: YYYY-Www[-D].
    if bytes.len() >= 8
        && all_digits(&value[..4])
        && bytes[4] == b'-'
        && bytes[5] == b'W'
        && all_digits(&value[6..8])
    {
        if bytes.len() >= 10 && bytes[8] == b'-' && bytes[9].is_ascii_digit() {
            let date = NaiveDate::parse_from_str(&value[..10], "%G-W%V-%u").ok()?;
            return Some((date, 10));
        }
        let with_day = format!("{}-1", &value[..8]);
        let date = NaiveDate::parse_from_str(&with_day, "%G-W%V-%u").ok()?;
        return Some((date, 8));
    }
    // Basic ISO week date: YYYYWww[D].
    if bytes.len() >= 7
        && all_digits(&value[..4])
        && bytes[4] == b'W'
        && all_digits(&value[5..7])
    {
        let end = if bytes.len() >= 8 && bytes[7].is_ascii_digit() {
            8
        } else {
            7
        };
        let with_day = if end == 8 {
            format!("{}-W{}-{}", &value[..4], &value[5..7], &value[7..8])
        } else {
            format!("{}-W{}-1", &value[..4], &value[5..7])
        };
        let date = NaiveDate::parse_from_str(&with_day, "%G-W%V-%u").ok()?;
        return Some((date, end));
    }
    None
}

const MICROS_PER_DAY: i64 = 86_400_000_000;

fn fraction_micros(frac: &str) -> Option<u32> {
    if !all_digits(frac) {
        return None;
    }
    let mut value: u32 = 0;
    let mut digits = 0;
    for b in frac.bytes().take(6) {
        value = value * 10 + u32::from(b - b'0');
        digits += 1;
    }
    for _ in digits..6 {
        value *= 10;
    }
    Some(value)
}

fn split_fraction(value: &str) -> (&str, Option<&str>) {
    match value.find(|c| c == '.' || c == ',') {
        Some(idx) => (&value[..idx], Some(&value[idx + 1..])),
        None => (value, None),
    }
}

/// Parse a `+HH[:MM[:SS[.ffffff]]]` or `+HH[MM[SS[.ffffff]]]` offset into
/// signed microseconds, matching Python 3.11+ `fromisoformat` offsets.
fn parse_offset_micros(value: &str) -> Option<i64> {
    let sign = match value.as_bytes().first()? {
        b'+' => 1i64,
        b'-' => -1i64,
        _ => return None,
    };
    let body = &value[1..];
    let (main, fraction) = split_fraction(body);
    let (hours, minutes, seconds, has_seconds) = if main.contains(':') {
        let parts: Vec<&str> = main.split(':').collect();
        if !(2..=3).contains(&parts.len()) {
            return None;
        }
        let h = parse_two_digits(parts[0])?;
        let m = parse_two_digits(parts[1])?;
        let s = if parts.len() == 3 {
            parse_two_digits(parts[2])?
        } else {
            0
        };
        (h, m, s, parts.len() == 3)
    } else if all_digits(main) {
        let parse_pair = |range: std::ops::Range<usize>| -> Option<u32> {
            main.get(range)?.parse().ok()
        };
        match main.len() {
            2 => (parse_pair(0..2)?, 0, 0, false),
            4 => (parse_pair(0..2)?, parse_pair(2..4)?, 0, false),
            6 => (
                parse_pair(0..2)?,
                parse_pair(2..4)?,
                parse_pair(4..6)?,
                true,
            ),
            _ => return None,
        }
    } else {
        return None;
    };
    if fraction.is_some() && !has_seconds {
        return None;
    }
    if hours >= 24 || minutes >= 60 || seconds >= 60 {
        return None;
    }
    let frac = match fraction {
        Some(frac) => i64::from(fraction_micros(frac)?),
        None => 0,
    };
    let total = i64::from(hours) * 3_600_000_000
        + i64::from(minutes) * 60_000_000
        + i64::from(seconds) * 1_000_000
        + frac;
    // Python's datetime.timezone requires an offset strictly within ±24h.
    if total >= MICROS_PER_DAY {
        return None;
    }
    Some(sign * total)
}

/// Returns the time and whether midnight rollover (`24:00[:00]`) advances
/// the date by one day (accepted by Python 3.14 `fromisoformat`).
fn parse_time_value(value: &str) -> Option<(NaiveTime, bool)> {
    let (main, fraction) = split_fraction(value);
    let micros = match fraction {
        Some(frac) => fraction_micros(frac)?,
        None => 0,
    };
    let (hour, minute, second, has_seconds) = if main.contains(':') {
        let parts: Vec<&str> = main.split(':').collect();
        if !(1..=3).contains(&parts.len()) {
            return None;
        }
        let h = parse_two_digits(parts[0])?;
        let m = if parts.len() >= 2 {
            parse_two_digits(parts[1])?
        } else {
            0
        };
        let s = if parts.len() == 3 {
            parse_two_digits(parts[2])?
        } else {
            0
        };
        (h, m, s, parts.len() == 3)
    } else {
        if !all_digits(main) {
            return None;
        }
        let mut bytes = main.bytes();
        let take2 = |bytes: &mut std::str::Bytes<'_>| -> Option<u32> {
            let a = bytes.next()?;
            let b = bytes.next()?;
            Some(u32::from(a - b'0') * 10 + u32::from(b - b'0'))
        };
        match main.len() {
            2 => (take2(&mut bytes)?, 0, 0, false),
            4 => (take2(&mut bytes)?, take2(&mut bytes)?, 0, false),
            6 => (
                take2(&mut bytes)?,
                take2(&mut bytes)?,
                take2(&mut bytes)?,
                true,
            ),
            _ => return None,
        }
    };
    if fraction.is_some() && !has_seconds {
        return None;
    }
    if hour == 24 {
        if minute != 0 || second != 0 || micros != 0 {
            return None;
        }
        return Some((NaiveTime::from_hms_opt(0, 0, 0)?, true));
    }
    if hour > 23 {
        return None;
    }
    Some((NaiveTime::from_hms_micro_opt(hour, minute, second, micros)?, false))
}

fn parse_time_and_offset(value: &str) -> Option<((NaiveTime, bool), Option<i64>)> {
    if value.is_empty() || value.contains('z') {
        return None;
    }
    let (time_part, offset) = if let Some(stripped) = value.strip_suffix('Z') {
        if stripped.contains('Z') || stripped.contains('+') || stripped.contains('-') {
            return None;
        }
        (stripped, Some(0))
    } else if let Some(pos) = value.find(|c| c == '+' || c == '-') {
        let offset = parse_offset_micros(&value[pos..])?;
        (&value[..pos], Some(offset))
    } else {
        if value.contains('Z') {
            return None;
        }
        (value, None)
    };
    Some((parse_time_value(time_part)?, offset))
}

fn digits_at(bytes: &[u8], start: usize, count: usize) -> Option<u32> {
    let mut value = 0u32;
    for &b in bytes.get(start..start + count)? {
        if !b.is_ascii_digit() {
            return None;
        }
        value = value * 10 + u32::from(b - b'0');
    }
    Some(value)
}

/// Fast path for the common `YYYY-MM-DDTHH:MM:SS[.ffffff]Z` timestamps.
/// Anything it does not recognise falls through to the fully permissive
/// parser below.
fn parse_timestamp_fast_z(value: &str) -> Option<i64> {
    let bytes = value.as_bytes();
    if bytes.len() < 20
        || bytes[4] != b'-'
        || bytes[7] != b'-'
        || bytes[10] != b'T'
        || bytes[13] != b':'
        || bytes[16] != b':'
    {
        return None;
    }
    let year = digits_at(bytes, 0, 4)?;
    if year == 0 {
        return None;
    }
    let month = digits_at(bytes, 5, 2)?;
    let day = digits_at(bytes, 8, 2)?;
    let hour = digits_at(bytes, 11, 2)?;
    let minute = digits_at(bytes, 14, 2)?;
    let second = digits_at(bytes, 17, 2)?;
    let micros = if bytes.len() == 20 {
        0
    } else {
        if bytes[19] != b'.' {
            return None;
        }
        let frac = &bytes[20..bytes.len() - 1];
        if frac.is_empty() {
            return None;
        }
        let mut value = 0u32;
        let mut digits = 0u32;
        for &b in frac {
            if !b.is_ascii_digit() {
                return None;
            }
            if digits < 6 {
                value = value * 10 + u32::from(b - b'0');
            }
            digits += 1;
        }
        for _ in digits..6 {
            value *= 10;
        }
        value
    };
    let date = NaiveDate::from_ymd_opt(year as i32, month, day)?;
    let time = NaiveTime::from_hms_micro_opt(hour, minute, second, micros)?;
    Some(date.and_time(time).and_utc().timestamp_micros())
}

/// Exact UTC microseconds since the Unix epoch, matching Python's
/// `datetime.fromisoformat(value.replace("Z", "+00:00"))` precision
/// (microseconds, years 1..=9999).
fn parse_timestamp_micros(value: &str) -> Option<i64> {
    if value.is_empty() {
        return None;
    }
    let bytes = value.as_bytes();
    let has_z = value.contains('Z');
    if has_z {
        let single_trailing_z = bytes.last() == Some(&b'Z')
            && !value[..value.len() - 1].contains('Z');
        if single_trailing_z {
            // Fast path for the usual `...Z` timestamps (no allocation): the
            // body parser handles the trailing Z like Python's replacement,
            // except that `dateZ` and date-only behave identically.
            if let Some(micros) = parse_timestamp_fast_z(value) {
                return Some(micros);
            }
            return parse_timestamp_body(value);
        }
        let replaced = value.replace('Z', "+00:00");
        return parse_timestamp_body(&replaced);
    }
    parse_timestamp_body(value)
}

fn parse_timestamp_body(value: &str) -> Option<i64> {
    if value.is_empty() {
        return None;
    }
    let (mut date, date_end) = parse_date_prefix(value)?;
    if !(1..=9999).contains(&date.year()) {
        return None;
    }
    let rest = &value[date_end..];
    if rest.is_empty() {
        return Some(date.and_hms_opt(0, 0, 0)?.and_utc().timestamp_micros());
    }
    if rest == "Z" {
        // Python's global `.replace("Z", "+00:00")` turns a trailing Z after a
        // bare date into the separator '+' followed by time 00:00.
        return Some(date.and_hms_opt(0, 0, 0)?.and_utc().timestamp_micros());
    }
    // Python accepts any single character as the date/time separator.
    let mut chars = rest.chars();
    let sep = chars.next()?;
    if sep == 'Z' {
        return None;
    }
    let time_tz = chars.as_str();
    if time_tz.is_empty() {
        return None;
    }
    let ((time, next_day), offset_micros) = parse_time_and_offset(time_tz)?;
    if next_day {
        date = date.succ_opt()?;
        if !(1..=9999).contains(&date.year()) {
            return None;
        }
    }
    let local_micros = date.and_time(time).and_utc().timestamp_micros();
    Some(local_micros - offset_micros.unwrap_or(0))
}

struct HealthOutput<'a> {
    reused: Vec<(&'a str, Vec<usize>)>,
    no_password: Vec<usize>,
    weak: Vec<(usize, String)>,
    old: Vec<usize>,
    missing_2fa: Vec<usize>,
    insecure: Vec<(usize, &'a str)>,
}

struct HealthInput {
    password: String,
    totp_missing: bool,
    revision: String,
    uris: Vec<String>,
}

struct HealthView<'a> {
    password: &'a str,
    totp_missing: bool,
    revision: &'a str,
    uris: Vec<&'a str>,
}

fn compute_health<'a>(
    inputs: &'a [HealthView<'a>],
    now_us: i64,
    old_days: i64,
) -> HealthOutput<'a> {
    let mut by_password: HashMap<&'a str, Vec<usize>> = HashMap::new();
    let mut password_order: Vec<&'a str> = Vec::new();
    let mut no_password = Vec::new();
    let mut weak = Vec::new();
    let mut old = Vec::new();
    let mut missing_2fa = Vec::new();
    let mut insecure = Vec::new();

    for (idx, item) in inputs.iter().enumerate() {
        if item.password.is_empty() {
            no_password.push(idx);
        } else {
            if !by_password.contains_key(item.password) {
                password_order.push(item.password);
            }
            by_password
                .entry(item.password)
                .or_default()
                .push(idx);
        }
        if let Some(reason) = password_weakness_reason(item.password) {
            weak.push((idx, reason));
        }
        if let Some(revised_us) = parse_timestamp_micros(item.revision) {
            let days = (now_us - revised_us).div_euclid(MICROS_PER_DAY);
            if days >= old_days {
                old.push(idx);
            }
        }
        if item.totp_missing {
            missing_2fa.push(idx);
        }
        for uri in &item.uris {
            if uri
                .trim_matches(is_py_whitespace)
                .to_lowercase()
                .starts_with("http://")
            {
                insecure.push((idx, *uri));
                break;
            }
        }
    }

    let mut reused: Vec<(&'a str, Vec<usize>)> = password_order
        .into_iter()
        .filter_map(|password| {
            let group = by_password.remove(password)?;
            if group.len() > 1 {
                Some((password, group))
            } else {
                None
            }
        })
        .collect();
    reused.sort_by(|a, b| {
        b.1.len()
            .cmp(&a.1.len())
            .then_with(|| a.1.first().cmp(&b.1.first()))
    });

    HealthOutput {
        reused,
        no_password,
        weak,
        old,
        missing_2fa,
        insecure,
    }
}

fn health_dict(py: Python<'_>, output: HealthOutput<'_>) -> PyResult<Py<PyAny>> {
    let dict = PyDict::new(py);
    dict.set_item("reused", output.reused)?;
    dict.set_item("no_password", output.no_password)?;
    dict.set_item("weak", output.weak)?;
    dict.set_item("old", output.old)?;
    dict.set_item("missing_2fa", output.missing_2fa)?;
    dict.set_item("insecure", output.insecure)?;
    Ok(dict.into_any().unbind())
}

/// Analyse login items passed as Python `Item` objects.  All indices refer to
/// the order of *items*.
#[pyfunction]
fn analyze_health(
    py: Python<'_>,
    items: &Bound<'_, PyAny>,
    now_us: i64,
    old_days: i64,
) -> PyResult<Py<PyAny>> {
    let mut inputs = Vec::new();
    for obj in items.try_iter()? {
        let obj = obj?;
        if let Ok(native) = obj.call_method0("native_health_fields") {
            let tuple = native.cast::<PyTuple>()?;
            let vals = tuple.as_slice();
            if vals.len() != 4 {
                return Err(pyo3::exceptions::PyValueError::new_err(
                    "Item.native_health_fields() returned an unexpected tuple",
                ));
            }
            let mut uris = Vec::new();
            for u in vals[3].try_iter()? {
                uris.push(u?.extract::<String>()?);
            }
            inputs.push(HealthInput {
                password: vals[0].extract()?,
                totp_missing: !vals[1].extract::<bool>()?,
                revision: vals[2].extract()?,
                uris,
            });
            continue;
        }
        let mut uris = Vec::new();
        let uri_obj = obj.getattr("uris")?;
        if !uri_obj.is_none() {
            for u in uri_obj.try_iter()? {
                uris.push(u?.extract::<String>()?);
            }
        }
        let totp = attr_string(&obj, "totp")?;
        inputs.push(HealthInput {
            password: attr_string(&obj, "password")?,
            totp_missing: totp.is_empty(),
            revision: attr_string(&obj, "revision_date")?,
            uris,
        });
    }
    let views: Vec<HealthView<'_>> = inputs
        .iter()
        .map(|item| HealthView {
            password: &item.password,
            totp_missing: item.totp_missing,
            revision: &item.revision,
            uris: item.uris.iter().map(String::as_str).collect(),
        })
        .collect();
    let output = compute_health(&views, now_us, old_days);
    health_dict(py, output)
}

/// Borrow the UTF-8 bytes of a Python ``str`` for as long as the object stays
/// alive (the caller keeps the source lists referenced during the call).
unsafe fn borrowed_str<'a>(py: Python<'_>, obj: *mut ffi::PyObject) -> PyResult<&'a str> {
    let mut size: ffi::Py_ssize_t = 0;
    let ptr = unsafe { ffi::PyUnicode_AsUTF8AndSize(obj, &mut size) };
    if ptr.is_null() {
        return Err(PyErr::fetch(py));
    }
    let bytes = unsafe { std::slice::from_raw_parts(ptr as *const u8, size as usize) };
    Ok(unsafe { std::str::from_utf8_unchecked(bytes) })
}

/// Bulk variant used by `health.analyze`: parallel Python lists are borrowed
/// directly (no per-item Python callback and no Rust String copies).
#[pyfunction]
fn analyze_health_bulk(
    py: Python<'_>,
    passwords: &Bound<'_, PyList>,
    totp_missing: &Bound<'_, PyList>,
    revisions: &Bound<'_, PyList>,
    uri_groups: &Bound<'_, PyList>,
    now_us: i64,
    old_days: i64,
) -> PyResult<Option<Py<PyAny>>> {
    let count = unsafe { ffi::PyList_GET_SIZE(passwords.as_ptr()) } as usize;
    let tots_len = unsafe { ffi::PyList_GET_SIZE(totp_missing.as_ptr()) } as usize;
    let revs_len = unsafe { ffi::PyList_GET_SIZE(revisions.as_ptr()) } as usize;
    let groups_len = unsafe { ffi::PyList_GET_SIZE(uri_groups.as_ptr()) } as usize;
    if tots_len != count || revs_len != count || groups_len != count {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "health input lists must have the same length",
        ));
    }
    let mut views: Vec<HealthView<'_>> = Vec::with_capacity(count);
    for idx in 0..count {
        let index = idx as ffi::Py_ssize_t;
        let password_ptr = unsafe { ffi::PyList_GET_ITEM(passwords.as_ptr(), index) };
        let totp_ptr = unsafe { ffi::PyList_GET_ITEM(totp_missing.as_ptr(), index) };
        let revision_ptr = unsafe { ffi::PyList_GET_ITEM(revisions.as_ptr(), index) };
        let group_ptr = unsafe { ffi::PyList_GET_ITEM(uri_groups.as_ptr(), index) };
        // Return None (the caller then uses the pure-Python path) for any
        // input outside the native ASCII/str contract, preserving Python
        // semantics for exotic values without paying for a Python-side guard
        // on every item.
        if unsafe { ffi::PyUnicode_Check(password_ptr) } == 0
            || unsafe { ffi::PyUnicode_Check(revision_ptr) } == 0
        {
            return Ok(None);
        }
        let password = unsafe { borrowed_str(py, password_ptr)? };
        let revision = unsafe { borrowed_str(py, revision_ptr)? };
        if !password.is_ascii() || !revision.is_ascii() {
            return Ok(None);
        }
        let missing = unsafe { ffi::PyObject_IsTrue(totp_ptr) };
        if missing < 0 {
            return Err(PyErr::fetch(py));
        }
        if unsafe { ffi::PyList_Check(group_ptr) } == 0 {
            return Ok(None);
        }
        let group_len = unsafe { ffi::PyList_GET_SIZE(group_ptr) };
        let mut uris: Vec<&str> = Vec::with_capacity(group_len as usize);
        for j in 0..group_len {
            let uri_ptr = unsafe { ffi::PyList_GET_ITEM(group_ptr, j) };
            if unsafe { ffi::PyUnicode_Check(uri_ptr) } == 0 {
                return Ok(None);
            }
            let uri = unsafe { borrowed_str(py, uri_ptr)? };
            if !uri.is_ascii() {
                return Ok(None);
            }
            uris.push(uri);
        }
        views.push(HealthView {
            password,
            totp_missing: missing != 0,
            revision,
            uris,
        });
    }
    let output = compute_health(&views, now_us, old_days);
    Ok(Some(health_dict(py, output)?))
}

// ------------------------------------------------------------------- TOTP

/// Python's `str.strip()` whitespace set (Rust's `char::is_whitespace`
/// omits the U+001C..U+001F control separators that Python includes).
fn is_py_whitespace(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

/// RFC 4648 base32 decoder matching the permissive behaviour used by
/// `base64.b32decode(secret.strip().replace(" ", "").upper() + "=" * ...)`.
fn b32_decode(secret: &str) -> Option<Vec<u8>> {
    let stripped = secret.trim_matches(is_py_whitespace);
    let mut cleaned: Vec<char> = stripped
        .chars()
        .filter(|&c| c != ' ')
        .map(|c| c.to_ascii_uppercase())
        .collect();
    let pad = (8 - cleaned.len() % 8) % 8;
    for _ in 0..pad {
        cleaned.push('=');
    }
    let total_len = cleaned.len();
    let data_end = cleaned.iter().position(|&c| c == '=').unwrap_or(total_len);
    if cleaned[data_end..].iter().any(|&c| c != '=') {
        return None;
    }
    let data_len = data_end;
    let required_pad = (8 - data_len % 8) % 8;
    if total_len - data_len != required_pad {
        return None;
    }
    let rem = data_len % 8;
    if rem == 1 || rem == 3 || rem == 6 {
        return None;
    }

    let mut out = Vec::with_capacity(data_len * 5 / 8);
    let mut bits: u32 = 0;
    let mut nbits: u32 = 0;
    for &c in &cleaned[..data_len] {
        let value = match c {
            'A'..='Z' => (c as u8 - b'A') as u32,
            '2'..='7' => (c as u8 - b'2' + 26) as u32,
            _ => return None,
        };
        bits = (bits << 5) | value;
        nbits += 5;
        if nbits >= 8 {
            nbits -= 8;
            out.push(((bits >> nbits) & 0xFF) as u8);
        }
    }
    Some(out)
}

fn totp_mac(key: &[u8], message: &[u8], algorithm: &str) -> Option<Vec<u8>> {
    let algorithm = algorithm.to_ascii_uppercase();
    let bytes = match algorithm.as_str() {
        "SHA256" => {
            let mut mac = Hmac::<Sha256>::new_from_slice(key).ok()?;
            mac.update(message);
            mac.finalize().into_bytes().to_vec()
        }
        "SHA512" => {
            let mut mac = Hmac::<Sha512>::new_from_slice(key).ok()?;
            mac.update(message);
            mac.finalize().into_bytes().to_vec()
        }
        _ => {
            let mut mac = Hmac::<Sha1>::new_from_slice(key).ok()?;
            mac.update(message);
            mac.finalize().into_bytes().to_vec()
        }
    };
    Some(bytes)
}

#[pyfunction]
fn generate_totp(
    secret: &str,
    digits: i32,
    period: i64,
    algorithm: &str,
    now: f64,
) -> Option<String> {
    if !now.is_finite() || period <= 0 || !(1..=12).contains(&digits) {
        return None;
    }
    let key = b32_decode(secret)?;
    let counter_f = (now / period as f64).floor();
    if !counter_f.is_finite() || counter_f < 0.0 || counter_f >= u64::MAX as f64 {
        return None;
    }
    let counter = counter_f as u64;
    let message = counter.to_be_bytes();
    let mac = totp_mac(&key, &message, algorithm)?;
    if mac.len() < 4 {
        return None;
    }
    let offset = (mac[mac.len() - 1] & 0x0F) as usize;
    if offset + 4 > mac.len() {
        return None;
    }
    let binary = u32::from_be_bytes([
        mac[offset],
        mac[offset + 1],
        mac[offset + 2],
        mac[offset + 3],
    ]) & 0x7FFF_FFFF;
    let modulus = 10u64.pow(digits as u32);
    let code = (binary as u64) % modulus;
    Some(format!("{:0width$}", code, width = digits as usize))
}

// ------------------------------------------------------- password strength

const SYMBOL_POOL: f64 = 24.0; // len(generator.SYMBOLS)

#[pyfunction]
fn password_strength(password: &str) -> (u8, &'static str, f64) {
    if password.is_empty() {
        return (0, "empty", 0.0);
    }
    let mut pool = 0u32;
    if password.chars().any(|c| c.is_lowercase()) {
        pool += 26;
    }
    if password.chars().any(|c| c.is_uppercase()) {
        pool += 26;
    }
    if password.chars().any(|c| c.is_numeric()) {
        pool += 10;
    }
    if password.chars().any(|c| !c.is_alphanumeric()) {
        pool += SYMBOL_POOL as u32;
    }
    let entropy = if pool > 0 {
        password.chars().count() as f64 * (pool as f64).log2()
    } else {
        0.0
    };
    if entropy >= 90.0 {
        (4, "excellent", entropy)
    } else if entropy >= 65.0 {
        (3, "strong", entropy)
    } else if entropy >= 45.0 {
        (2, "good", entropy)
    } else if entropy >= 25.0 {
        (1, "fair", entropy)
    } else {
        (0, "weak", entropy)
    }
}

// ------------------------------------------------------------------ module

#[pyfunction]
fn fuzzy_subsequence(needle: &str, haystack: &str) -> bool {
    fuzzy_subsequence_inner(needle, haystack)
}

#[pyfunction]
fn fuzzy_match(needle: &str, haystack: &str) -> i64 {
    fuzzy_match_inner(needle, haystack)
}

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(fuzzy_subsequence, m)?)?;
    m.add_function(wrap_pyfunction!(fuzzy_match, m)?)?;
    m.add_function(wrap_pyfunction!(password_weakness, m)?)?;
    m.add_function(wrap_pyfunction!(analyze_health, m)?)?;
    m.add_function(wrap_pyfunction!(analyze_health_bulk, m)?)?;
    m.add_function(wrap_pyfunction!(generate_totp, m)?)?;
    m.add_function(wrap_pyfunction!(password_strength, m)?)?;
    m.add_class::<SearchIndex>()?;
    Ok(())
}
