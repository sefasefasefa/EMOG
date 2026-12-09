use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Mutex;

#[derive(Debug, Clone)]
pub struct RenderJob {
    pub id: String,
    pub status: String,
    pub progress: u8,
    pub error: Option<String>,
    pub output: Option<PathBuf>,
    pub manifest: Option<serde_json::Value>,
}

pub struct JobStore {
    inner: Mutex<HashMap<String, RenderJob>>,
}

impl JobStore {
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(HashMap::new()),
        }
    }

    pub fn insert(&self, job: RenderJob) {
        self.inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .insert(job.id.clone(), job);
    }

    pub fn get(&self, id: &str) -> Option<RenderJob> {
        self.inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .get(id)
            .cloned()
    }

    pub fn update<F>(&self, id: &str, f: F) -> bool
    where
        F: FnOnce(&mut RenderJob),
    {
        let mut jobs = self
            .inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        let Some(job) = jobs.get_mut(id) else {
            return false;
        };
        f(job);
        true
    }

    pub fn len(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .len()
    }
}

impl Default for JobStore {
    fn default() -> Self {
        Self::new()
    }
}
