"""Run PDF processing outside Streamlit's rerun cycle.

A Streamlit script run is cancelled when the user navigates or the widgets rerun, so a long
parse + LLM job cannot live inside it. The worker owns a small thread pool and remembers which
batches it is running so the UI can tell "processing" from "interrupted by a restart".
"""

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from config.settings import Settings
from models import MappingRun, UploadBatch
from services.chunk_selection import process_batch
from services.pdf_extraction_agent import PROMPT_VERSION

LOGGER = logging.getLogger(__name__)

ProcessFunction = Callable[[sessionmaker[Session], Settings, UUID], str]


class BatchWorker:
    def __init__(self, sessions: sessionmaker[Session], settings: Settings,
                 process: ProcessFunction = process_batch, max_workers: int = 2) -> None:
        self._sessions = sessions
        self._settings = settings
        self._process = process
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="handover-batch")
        self._lock = Lock()
        self._running: dict[UUID, Future] = {}
        self._errors: dict[UUID, str] = {}

    def submit(self, batch_id: UUID) -> bool:
        """Queue a batch; False when it is already queued or running."""
        with self._lock:
            if batch_id in self._running:
                return False
            self._errors.pop(batch_id, None)
            future = self._pool.submit(self._run, batch_id)
            self._running[batch_id] = future
        return True

    def _run(self, batch_id: UUID) -> None:
        try:
            self._process(self._sessions, self._settings, batch_id)
        except (ValueError, OSError, RuntimeError) as exc:
            # process_batch already marked the batch failed; keep only a non-sensitive code.
            self._errors[batch_id] = type(exc).__name__
            LOGGER.warning("batch_id=%s worker_error=%s", batch_id, type(exc).__name__)
        finally:
            with self._lock:
                self._running.pop(batch_id, None)

    def is_running(self, batch_id: UUID) -> bool:
        with self._lock:
            return batch_id in self._running

    def last_error(self, batch_id: UUID) -> str | None:
        return self._errors.get(batch_id)

    def recover_interrupted(self, batch_id: UUID) -> bool:
        """Mark a batch failed when the database says processing but no worker owns it."""
        if self.is_running(batch_id):
            return False
        with self._sessions.begin() as session:
            batch = session.get(UploadBatch, batch_id, with_for_update=True)
            if batch is None or batch.status != "processing":
                return False
            session.add(MappingRun(batch_id=batch_id, model_name=self._settings.model_id,
                                   prompt_version=PROMPT_VERSION, status="failed",
                                   mapping_result={"diagnostic": "interrupted"}))
            batch.status = "failed"
        return True

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True)
