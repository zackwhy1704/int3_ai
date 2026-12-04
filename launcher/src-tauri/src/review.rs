//! The Review tab (M5, docs/M5_M365_INGEST_DESIGN.md §5): a scope owner's pending proposals, approve / edit /
//! reject one at a time (no batch actions), and a Windows notification when more are waiting. The server
//! decides who may see and decide what (/launcher/review/*, local edge); this side only builds requests.

/// A proposal id is a UUID; anything else never reaches a request path.
pub fn valid_proposal_id(id: &str) -> bool {
    id.len() == 36
        && id.char_indices().all(|(i, c)| if matches!(i, 8 | 13 | 18 | 23) { c == '-' } else { c.is_ascii_hexdigit() })
}

/// The request path for one decision, or None for anything that is not approve / edit / reject on a valid id.
/// There is deliberately no batch form.
pub fn decision_path(id: &str, action: &str) -> Option<String> {
    (valid_proposal_id(id) && matches!(action, "approve" | "edit" | "reject"))
        .then(|| format!("/launcher/review/proposals/{id}/{action}"))
}

/// Notify only when more proposals are waiting than at the last check (a decision or a quiet poll is not news).
pub fn should_notify(last_seen: i64, pending: i64) -> bool {
    pending > last_seen && pending > 0
}

pub fn notice_body(pending: i64) -> String {
    if pending == 1 {
        "1 proposed fact is waiting for your review in int3.".into()
    } else {
        format!("{pending} proposed facts are waiting for your review in int3.")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_uuid_reaches_the_request_path() {
        let id = "3f2b8c1e-9a4d-4e2f-8b1a-0c9d8e7f6a5b";
        assert!(valid_proposal_id(id));
        for bad in ["", "../x", "3f2b8c1e9a4d4e2f8b1a0c9d8e7f6a5b", "3f2b8c1e-9a4d-4e2f-8b1a-0c9d8e7f6a5g",
                    "3f2b8c1e-9a4d-4e2f-8b1a-0c9d8e7f6a5b/../../x"] {
            assert!(!valid_proposal_id(bad), "{bad}");
        }
    }

    #[test]
    fn one_decision_at_a_time_and_no_batch() {
        let id = "3f2b8c1e-9a4d-4e2f-8b1a-0c9d8e7f6a5b";
        assert_eq!(decision_path(id, "approve").unwrap(), format!("/launcher/review/proposals/{id}/approve"));
        assert!(decision_path(id, "edit").is_some() && decision_path(id, "reject").is_some());
        for bad in ["approve-all", "batch", "delete", ""] {
            assert!(decision_path(id, bad).is_none(), "{bad}");
        }
        assert!(decision_path("all", "approve").is_none());
    }

    #[test]
    fn a_notification_only_when_more_are_waiting() {
        assert!(should_notify(0, 2));
        assert!(should_notify(2, 3));
        assert!(!should_notify(3, 3), "nothing new");
        assert!(!should_notify(3, 2), "a decision is not news");
        assert!(!should_notify(0, 0));
        assert_eq!(notice_body(1), "1 proposed fact is waiting for your review in int3.");
        assert_eq!(notice_body(4), "4 proposed facts are waiting for your review in int3.");
    }
}
