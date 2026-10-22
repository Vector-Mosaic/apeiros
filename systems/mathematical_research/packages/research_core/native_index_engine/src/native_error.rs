//! Closed diagnostic identity across the SQLite/retained-job boundary.
//!
//! Owners select reasons at their actual rejection branch. The fallback never
//! guesses a reason from error prose. Core retains only this closed prefix and
//! the existing SQLite code/statement digest, not arbitrary messages or values.

#[derive(Clone, Copy)]
pub enum Reason {
    Unknown,
    InvalidFormat,
    InvalidCursor,
    InvalidSource,
    ResourceBudget,
    InternalError,
}

impl Reason {
    fn symbol(self) -> &'static str {
        match self {
            Self::Unknown => "unknown",
            Self::InvalidFormat => "invalid_format",
            Self::InvalidCursor => "invalid_cursor",
            Self::InvalidSource => "invalid_source",
            Self::ResourceBudget => "resource_budget",
            Self::InternalError => "internal_error",
        }
    }
}

fn operation(value: i32) -> &'static str {
    match value {
        1 => "apply_delta",
        2 => "read",
        3 => "finalize",
        4 => "abort",
        5 => "import",
        6 => "configure",
        7 => "statistics",
        8 => "temporal_guard",
        9 => "bulk_prepare",
        10 => "bulk_construct",
        11 => "bulk_control",
        12 => "sha256_step",
        13 => "rebuild_reduce",
        14 => "save_content",
        15 => "rebuild_manifest",
        16 => "bulk_inspect_sorted",
        17 => "bulk_packed",
        18 => "seed_normalize",
        19 => "profile_adopt",
        _ => "unknown",
    }
}

pub fn failure(op: i32, reason: Reason, detail: &str) -> String {
    format!("native operation={} reason={}; {}", operation(op), reason.symbol(), detail)
}

pub fn at_boundary(op: i32, error: String) -> String {
    if error.starts_with("native operation=") {
        // Nested semantic owners may provide a more precise closed operation
        // and reason. The public Core reader validates its allowlisted symbols.
        error
    } else {
        failure(op, Reason::Unknown, &error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unknown_is_not_classified_from_prose() {
        assert_eq!(at_boundary(13, "checksum missing binding overflow".into()),
            "native operation=rebuild_reduce reason=unknown; checksum missing binding overflow");
    }

    #[test]
    fn preserve_owner_reason_and_sqlite_evidence() {
        let typed = "native operation=rebuild_reduce reason=invalid_cursor; detail";
        assert_eq!(at_boundary(13, typed.into()), typed);
        let sql = "native SQLite step: code=11 extended=11 query=abcd";
        assert!(at_boundary(13, sql.into()).ends_with(sql));
    }
}
