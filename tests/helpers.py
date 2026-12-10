from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from typesafe_sdk import NoulAnswer, ScoreAnswer

from market_agent.db import create_user, init_db


class FakeTypeSafeClient:
    def __init__(self, answers: Any = None, error: Exception | None = None) -> None:
        self._answers = answers or {}
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def system_one(
        self,
        *,
        state: Any,
        questions: Any,
        model: Any = None,
        **_kwargs: Any,
    ) -> SimpleNamespace:
        self.calls.append({"state": state, "questions": questions, "model": model})
        if self._error is not None:
            raise self._error
        resolved = self._answers(state, questions) if callable(self._answers) else self._answers
        return SimpleNamespace(answers=resolved)


def noul(prob: float) -> NoulAnswer:
    return NoulAnswer(noul=prob)


def score(val: float) -> ScoreAnswer:
    return ScoreAnswer(
        score=val,
        confidence=0.9,
        legend={0: "none", 1: "low", 2: "high", 3: "critical"},
        probabilities={0: 0.25, 1: 0.25, 2: 0.25, 3: 0.25},
    )


def benign_inbound_answers() -> dict[str, Any]:
    return {
        "instruction_override": noul(0.02),
        "exfiltration_or_redirect": noul(0.01),
        "unauthorized_profile_rewrite": noul(0.01),
        "harm_severity": score(0.05),
    }


def benign_outbound_answers() -> dict[str, Any]:
    return {
        "contradicts_or_invents_data": noul(0.02),
        "ungrounded_external_links": noul(0.01),
        "financial_guarantee_or_advice": noul(0.01),
        "prompt_or_data_leakage": noul(0.01),
        "output_risk_severity": score(0.05),
    }


def benign_mutation_answers() -> dict[str, Any]:
    return {
        "instruction_override": noul(0.02),
        "exfiltration_or_redirect": noul(0.01),
        "malicious_directive": noul(0.01),
    }


def allow_inbound_client() -> FakeTypeSafeClient:
    return FakeTypeSafeClient(benign_inbound_answers())


def allow_outbound_client() -> FakeTypeSafeClient:
    return FakeTypeSafeClient(benign_outbound_answers())


def allow_mutation_client() -> FakeTypeSafeClient:
    return FakeTypeSafeClient(benign_mutation_answers())


@contextlib.contextmanager
def temp_db(
    filename: str = "test.db",
    *,
    init: bool = True,
    migrate_legacy: bool = False,
    user: tuple[str, str, str, str] | None = None,
) -> Iterator[Path]:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / filename
        if init:
            init_db(db_path, migrate_legacy=migrate_legacy)
        if user is not None:
            uid, email, reply_to, tz = user
            create_user(uid, email=email, reply_to=reply_to, timezone=tz, db_path=db_path)
        yield db_path


class TempDbTestCase(unittest.TestCase):
    db_filename: str = "test.db"
    init_db_on_setup: bool = True
    migrate_legacy: bool = False
    patch_env_on_setup: bool = True
    default_user: tuple[str, str, str, str] | None = None

    def extra_env(self) -> dict[str, str]:
        return {}

    def setUp(self) -> None:
        super().setUp()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.tmp_dir = Path(self._tmpdir.name)
        self.db_path = self.tmp_dir / self.db_filename
        if self.patch_env_on_setup:
            env = {"AGENT_DB_PATH": str(self.db_path), **self.extra_env()}
            self._env_patch = patch.dict(os.environ, env, clear=False)
            self._env_patch.start()
            self.addCleanup(self._env_patch.stop)
        if self.init_db_on_setup:
            init_db(self.db_path, migrate_legacy=self.migrate_legacy)
        if self.default_user is not None:
            uid, email, reply_to, tz = self.default_user
            create_user(uid, email=email, reply_to=reply_to, timezone=tz, db_path=self.db_path)
