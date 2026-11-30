//! Internal Rust pub-sub event bus + persistent deduplicated workflow events.

use serde_json::{json, Value};
use tokio::sync::broadcast;

use crate::workflows::persistence::WorkflowPersistence;
use crate::workflows::types::WorkflowEventRecord;

const EVENT_BUS_CAPACITY: usize = 256;

#[derive(Debug, Clone)]
pub struct InternalWorkflowEvent {
    pub id: String,
    pub event_type: String,
    pub source: String,
    pub payload: Value,
    pub created_at: String,
}

#[derive(Clone)]
pub struct WorkflowEventBus {
    tx: broadcast::Sender<InternalWorkflowEvent>,
    persistence: WorkflowPersistence,
}

impl WorkflowEventBus {
    pub fn new(persistence: WorkflowPersistence) -> Self {
        let (tx, _) = broadcast::channel(EVENT_BUS_CAPACITY);
        Self { tx, persistence }
    }

    pub fn subscribe(&self) -> broadcast::Receiver<InternalWorkflowEvent> {
        self.tx.subscribe()
    }

    /// Persists the event with optional `dedup_key` idempotency guard and broadcasts internally.
    /// Returns `Ok(None)` if an identical `dedup_key` was already recorded.
    pub async fn publish(
        &self,
        event_type: &str,
        source: &str,
        dedup_key: Option<String>,
        payload: Value,
    ) -> Result<Option<WorkflowEventRecord>, String> {
        let rec_opt = self
            .persistence
            .record_event_with_dedup(event_type, source, dedup_key, payload.clone())
            .await?;

        if let Some(ref rec) = rec_opt {
            let _ = self.tx.send(InternalWorkflowEvent {
                id: rec.id.clone(),
                event_type: rec.event_type.clone(),
                source: rec.source.clone(),
                payload: json!(rec.payload),
                created_at: rec.created_at.clone(),
            });
        }
        Ok(rec_opt)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;
    use tempfile::tempdir;
    use crate::storage::sqlite::SqliteDatabase;

    #[tokio::test]
    async fn deduplicates_events_by_dedup_key() {
        let dir = tempdir().unwrap();
        let db = Arc::new(SqliteDatabase::open(dir.path().join("ev_test.db")).unwrap());
        let persistence = WorkflowPersistence::new(db);
        let bus = WorkflowEventBus::new(persistence);
        let mut rx = bus.subscribe();

        let first = bus
            .publish("mission.completed", "mission_worker", Some("m-42-done".into()), json!({"mission_id": "m-42"}))
            .await
            .unwrap();
        assert!(first.is_some());

        let dup = bus
            .publish("mission.completed", "mission_worker", Some("m-42-done".into()), json!({"mission_id": "m-42"}))
            .await
            .unwrap();
        assert!(dup.is_none());

        let ev = rx.recv().await.unwrap();
        assert_eq!(ev.event_type, "mission.completed");
        assert!(rx.try_recv().is_err());
    }
}
