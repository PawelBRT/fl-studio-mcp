"""Tests for pipeline with a fake renderer and a fake FL check. No FL is started.

Run: python -B tests/test_pipeline.py (needs numpy; builds real FLPs from the
read-only template into temp directories).
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _paths  # noqa: F401  (puts the repo root on sys.path)
try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None
from fl_studio.music import pipeline, plan as music_plan  # noqa: E402
from fl_studio.providers import render  # noqa: E402
from _paths import M1_PLAN, TEMPLATE_FLP, needs_m1, needs_template  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RATE = 8000  # low rate keeps the fake renders small; measure works at any rate
BAR_S = 240 / 136.0


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(path: Path) -> dict:
    return {str(p.relative_to(path)): file_hash(p) for p in sorted(path.rglob("*")) if p.is_file()}


OK_PROVENANCE = {"job_id": "render-fake", "status": "completed", "application_exit_observed": True,
                 "renderer_may_be_running": False}


class FakeRenderer:
    """Writes a synthetic WAV per FLP. Records every call; never starts FL."""

    def __init__(self, plan, silent_roles=(), clip=False, short=False, fail_on=None, return_code=0, raise_on=None,
                 wav_dir=None, provenance=None, touch_flp=False):
        self.plan, self.silent_roles, self.clip, self.short = plan, set(silent_roles), clip, short
        self.fail_on, self.return_code, self.raise_on = fail_on, return_code, raise_on
        self.wav_dir, self.touch_flp = wav_dir, touch_flp
        self.provenance = OK_PROVENANCE | (provenance or {})
        self.calls: list[str] = []

    def __call__(self, flp_path: Path, out_dir: Path) -> dict:
        self.calls.append(flp_path.name)
        if self.raise_on == flp_path.name:
            raise RuntimeError("render exploded")
        bar = int(round(RATE * BAR_S))
        signal = np.zeros(bar * self.plan["bars"] + RATE // 10)
        role = flp_path.stem[5:] if flp_path.stem.startswith("stem-") else None
        roles = [role] if role else [p["role"] for p in self.plan["parts"]]
        if role not in self.silent_roles:
            tone = np.sin(2 * np.pi * 220 * np.arange(len(signal)) / RATE) * (1.0 if self.clip else 0.3)
            for name in roles:
                for b in music_plan.section_bars(self.plan, name):
                    signal[(b - 1) * bar:b * bar] = tone[(b - 1) * bar:b * bar]
        if self.short:
            signal = signal[:bar * 2]
        wav = (self.wav_dir or out_dir) / f"{flp_path.stem}.wav"
        wav.parent.mkdir(parents=True, exist_ok=True)
        if self.touch_flp:
            flp_path.write_bytes(flp_path.read_bytes() + b"x")
        pcm = np.clip(np.round(signal * 32768), -32768, 32767).astype("<i2")
        with wave.open(str(wav), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(RATE)
            handle.writeframes(pcm.tobytes())
        return {"wav": str(wav), "seconds": 0.1, "return_code": self.return_code, **self.provenance}


@needs_template
@needs_m1
@unittest.skipIf(np is None, "numpy not installed")
class PipelineCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.plan = json.loads(M1_PLAN.read_text(encoding="utf-8"))
        self.plan_path = self.tmp / "inputs" / "plan.json"
        self.plan_path.parent.mkdir()
        self.write_plan(self.plan)
        self.out = self.tmp / "out"
        self.template_hash = file_hash(TEMPLATE_FLP)

    def write_plan(self, plan):
        self.plan_path.write_text(json.dumps(plan), encoding="utf-8")

    def run_pipeline(self, renderer, fl_running=lambda: False, **kwargs):
        return pipeline.run(self.plan_path, self.out, renderer=renderer, fl_running=fl_running, **kwargs)

    def checks(self, record):
        return {(c["name"], c.get("role")): c["passed"] for c in record["checks"]}

    def run_json(self):
        return json.loads((self.out / "run.json").read_text(encoding="utf-8"))

    def tearDown(self):
        self.assertEqual(file_hash(TEMPLATE_FLP), self.template_hash)  # template is never modified


class TestOkPath(PipelineCase):
    def test_ok_run_writes_everything_inside_out_dir(self):
        before = tree(self.tmp)
        renderer = FakeRenderer(self.plan)
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "ok", record["checks"])
        self.assertEqual(renderer.calls, ["mix.flp"])
        after = tree(self.tmp)
        new = {k for k in after if k not in before}
        self.assertTrue(all(k.startswith("out") for k in new), new)
        self.assertEqual({k: v for k, v in before.items()}, {k: after[k] for k in before})
        self.assertEqual({"out\\mix.flp", "out\\mix.wav", "out\\run.json", "out\\run.started.json"}, {k.replace("/", "\\") for k in new})
        saved = self.run_json()
        self.assertEqual(saved["status"], "ok")
        self.assertEqual(saved["evidence_level"], "synthetic")
        self.assertEqual(saved["plan_sha256"], file_hash(self.plan_path))
        self.assertEqual(saved["template_sha256"], file_hash(TEMPLATE_FLP))
        self.assertEqual(saved["render"]["mix"], {"wav": "mix.wav", "seconds": 0.1, "return_code": 0, **OK_PROVENANCE})
        self.assertEqual(saved["flp"]["mix"]["sha256"], file_hash(self.out / "mix.flp"))
        self.assertEqual(saved["measurements"]["mix"]["sha256"], file_hash(self.out / "mix.wav"))
        self.assertEqual([w["code"] for w in saved["validation"]["warnings"]], ["OUT_OF_SCALE"])
        self.assertTrue(saved["started_at"] <= saved["finished_at"])
        self.assertEqual(self.checks(saved), {("DURATION", None): True, ("NO_SILENT_BARS", None): True,
                                              ("NO_CLIPPING", None): True})

    def test_summary_is_at_most_ten_lines(self):
        record = self.run_pipeline(FakeRenderer(self.plan))
        lines = pipeline.summary_lines(record)
        self.assertLessEqual(len(lines), 10)
        self.assertEqual(lines[0], "status: ok")


class TestChecks(PipelineCase):
    def test_clipping_needs_attention(self):
        record = self.run_pipeline(FakeRenderer(self.plan, clip=True))
        self.assertEqual(record["status"], "needs_attention")
        self.assertFalse(self.checks(record)[("NO_CLIPPING", None)])

    def test_short_render_needs_attention(self):
        record = self.run_pipeline(FakeRenderer(self.plan, short=True))
        self.assertEqual(record["status"], "needs_attention")
        self.assertFalse(self.checks(record)[("DURATION", None)])

    def test_silent_mix_needs_attention(self):
        record = self.run_pipeline(FakeRenderer(self.plan, silent_roles=[None]))
        self.assertEqual(record["status"], "needs_attention")
        self.assertFalse(self.checks(record)[("NO_SILENT_BARS", None)])


class TestRejected(PipelineCase):
    def test_invalid_plan_is_rejected_without_building_or_rendering(self):
        self.plan["bars"] = 0
        self.write_plan(self.plan)
        renderer = FakeRenderer(self.plan | {"bars": 8})
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(renderer.calls, [])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["run.json", "run.started.json"])
        self.assertEqual(self.run_json()["status"], "rejected")
        self.assertIn("OUT_OF_RANGE", [e["code"] for e in record["validation"]["errors"]])

    def test_unreadable_plan(self):
        self.plan_path.write_text("{not json", encoding="utf-8")
        record = self.run_pipeline(FakeRenderer(self.plan))
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(record["validation"]["errors"][0]["code"], "PLAN_UNREADABLE")

    def test_unknown_template_id(self):
        self.plan["template"] = "../evil"
        self.write_plan(self.plan)
        record = self.run_pipeline(FakeRenderer(self.plan))
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(record["validation"]["errors"][0]["code"], "TEMPLATE_MISMATCH")

    def test_template_hash_mismatch_uses_root(self):
        fake_root = self.tmp / "root"
        target = fake_root / "projects" / "rhythm-techno-01" / TEMPLATE_FLP.name
        target.parent.mkdir(parents=True)
        target.write_bytes(b"not the template")
        record = self.run_pipeline(FakeRenderer(self.plan), root=fake_root)
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(record["validation"]["errors"][0]["code"], "TEMPLATE_HASH_MISMATCH")

    def test_output_exists_when_run_json_present(self):
        first = self.run_pipeline(FakeRenderer(self.plan))
        self.assertEqual(first["status"], "ok")
        snapshot = tree(self.out)
        renderer = FakeRenderer(self.plan)
        second = self.run_pipeline(renderer)
        self.assertEqual((second["status"], second["code"]), ("rejected", "OUTPUT_EXISTS"))
        self.assertEqual(renderer.calls, [])
        self.assertEqual(tree(self.out), snapshot)

    def test_existing_flp_is_never_overwritten(self):
        self.out.mkdir()
        (self.out / "mix.flp").write_bytes(b"precious")
        renderer = FakeRenderer(self.plan)
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(record["validation"]["errors"][0]["code"], "OUTPUT_EXISTS")
        self.assertEqual((self.out / "mix.flp").read_bytes(), b"precious")
        self.assertEqual(renderer.calls, [])


class TestBlockedAndFailed(PipelineCase):
    def test_fl_running_blocks_the_render_and_keeps_the_flp(self):
        renderer = FakeRenderer(self.plan)
        record = self.run_pipeline(renderer, fl_running=lambda: True)
        self.assertEqual(record["status"], "blocked_fl_running")
        self.assertEqual(renderer.calls, [])
        self.assertTrue((self.out / "mix.flp").is_file())
        self.assertEqual(self.run_json()["status"], "blocked_fl_running")

    def test_render_failure_is_recorded_and_not_retried(self):
        renderer = FakeRenderer(self.plan, raise_on="mix.flp")
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "render_failed")
        self.assertIn("render exploded", record["error"])
        self.assertEqual(renderer.calls, ["mix.flp"])
        self.assertEqual(self.run_json()["status"], "render_failed")

    def test_nonzero_return_code_is_a_failure_without_retry(self):
        renderer = FakeRenderer(self.plan, return_code=1)
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "render_failed")
        self.assertEqual(renderer.calls, ["mix.flp"])

    def test_missing_wav_is_a_failure(self):
        record = self.run_pipeline(lambda flp, out: {"wav": str(out / "gone.wav"), "seconds": 0.0, "return_code": 0})
        self.assertEqual(record["status"], "render_failed")
        self.assertIn("gone.wav", record["error"])


class TestProvenance(PipelineCase):
    def test_wav_from_another_directory_is_rejected(self):
        elsewhere = self.tmp / "elsewhere"
        record = self.run_pipeline(FakeRenderer(self.plan, wav_dir=elsewhere))
        self.assertEqual((record["status"], record["error_code"]), ("render_failed", "WAV_OUTSIDE_RUN"))
        self.assertEqual(self.run_json()["render"]["mix"]["job_id"], "render-fake")
        self.assertEqual(record["measurements"], {})

    def test_wav_in_a_subdirectory_is_recorded_relative(self):
        record = self.run_pipeline(FakeRenderer(self.plan, wav_dir=self.out / "render" / "job"))
        self.assertEqual(record["status"], "ok")
        self.assertEqual(record["render"]["mix"]["wav"], "render/job/mix.wav")

    def test_flp_modified_during_render_is_rejected(self):
        record = self.run_pipeline(FakeRenderer(self.plan, touch_flp=True))
        self.assertEqual((record["status"], record["error_code"]), ("render_failed", "FLP_CHANGED"))

    def test_flp_modified_before_render_is_rejected_without_rendering(self):
        renderer = FakeRenderer(self.plan)
        record = self.run_pipeline(renderer, fl_running=lambda: (self.out / "mix.flp").write_bytes(b"x") and False)
        self.assertEqual(record["error_code"], "FLP_CHANGED")
        self.assertEqual(renderer.calls, [])

    def test_second_run_into_the_same_out_dir_is_in_progress(self):
        self.out.mkdir()
        (self.out / "run.started.json").write_text("{}", encoding="utf-8")
        renderer = FakeRenderer(self.plan)
        record = self.run_pipeline(renderer)
        self.assertEqual((record["status"], record["code"]), ("rejected", "RUN_IN_PROGRESS"))
        self.assertEqual(renderer.calls, [])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["run.started.json"])

    def test_reservation_records_start_and_plan_and_is_kept(self):
        self.run_pipeline(FakeRenderer(self.plan))
        reserved = json.loads((self.out / "run.started.json").read_text(encoding="utf-8"))
        self.assertEqual(reserved["plan"], str(self.plan_path))
        self.assertIn("started_at", reserved)

    def test_renderer_without_optional_fields_records_nulls(self):
        base = FakeRenderer(self.plan)

        def bare(flp, out):
            return base(flp, out) | {k: None for k in OK_PROVENANCE}

        record = self.run_pipeline(bare)
        self.assertEqual(record["status"], "ok")
        self.assertEqual({k: record["render"]["mix"][k] for k in OK_PROVENANCE}, {k: None for k in OK_PROVENANCE})


class TestUnknownState(PipelineCase):
    def assert_unknown(self, record, renderer, calls):
        self.assertEqual(record["status"], "render_unknown")
        self.assertIn("human", record["error"])
        self.assertEqual(renderer.calls, calls)
        self.assertEqual(self.run_json()["status"], "render_unknown")

    def test_renderer_may_be_running_is_unknown(self):
        renderer = FakeRenderer(self.plan, provenance={"renderer_may_be_running": True})
        record = self.run_pipeline(renderer, stems=True)
        self.assert_unknown(record, renderer, ["mix.flp"])
        self.assertEqual(record["render"]["mix"]["renderer_may_be_running"], True)

    def test_non_terminal_status_is_unknown(self):
        renderer = FakeRenderer(self.plan, provenance={"status": "rendering"})
        self.assert_unknown(self.run_pipeline(renderer), renderer, ["mix.flp"])

    def test_failure_without_confirmed_exit_is_unknown(self):
        renderer = FakeRenderer(self.plan, provenance={"status": "timed_out", "application_exit_observed": False})
        self.assert_unknown(self.run_pipeline(renderer), renderer, ["mix.flp"])

    def test_failure_with_confirmed_exit_is_plain_render_failed(self):
        renderer = FakeRenderer(self.plan, provenance={"status": "failed"})
        record = self.run_pipeline(renderer)
        self.assertEqual(record["status"], "render_failed")
        self.assertEqual(renderer.calls, ["mix.flp"])

    def test_unknown_stem_render_makes_the_run_unknown_and_stops(self):
        class Flaky(FakeRenderer):
            def __call__(self, flp, out):
                info = super().__call__(flp, out)
                if flp.name == "stem-clap.flp":
                    info |= {"status": "timed_out", "application_exit_observed": False}
                return info

        renderer = Flaky(self.plan)
        record = self.run_pipeline(renderer, stems=True)
        self.assert_unknown(record, renderer, ["mix.flp", "stem-kick.flp", "stem-clap.flp"])
        self.assertFalse(self.checks(record)[("STEM_FAILED", "clap")])


class TestStems(PipelineCase):
    def test_stems_all_audible(self):
        renderer = FakeRenderer(self.plan)
        record = self.run_pipeline(renderer, stems=True)
        self.assertEqual(record["status"], "ok", record["checks"])
        roles = [p["role"] for p in self.plan["parts"]]
        self.assertEqual(renderer.calls, ["mix.flp"] + [f"stem-{r}.flp" for r in roles])
        for role in roles:
            self.assertTrue((self.out / f"stem-{role}.flp").is_file())
            self.assertTrue(self.checks(record)[("ROLE_SILENT", role)])

    def test_one_silent_stem_is_flagged(self):
        record = self.run_pipeline(FakeRenderer(self.plan, silent_roles=["hat"]), stems=True)
        self.assertEqual(record["status"], "needs_attention")
        failed = [role for (name, role), ok in self.checks(record).items() if name == "ROLE_SILENT" and not ok]
        self.assertEqual(failed, ["hat"])

    def test_stem_render_failure_stops_the_remaining_stems(self):
        renderer = FakeRenderer(self.plan, raise_on="stem-clap.flp")
        record = self.run_pipeline(renderer, stems=True)
        self.assertEqual(renderer.calls, ["mix.flp", "stem-kick.flp", "stem-clap.flp"])
        self.assertEqual(record["status"], "needs_attention")
        self.assertFalse(self.checks(record)[("STEM_FAILED", "clap")])
        self.assertFalse((self.out / "stem-hat.flp").exists())

    def test_fl_starting_mid_run_stops_stems(self):
        states = iter([False, True])  # closed for the mix, running before the first stem
        renderer = FakeRenderer(self.plan)
        record = self.run_pipeline(renderer, fl_running=lambda: next(states, True), stems=True)
        self.assertEqual(renderer.calls, ["mix.flp"])
        self.assertFalse(self.checks(record)[("STEM_FAILED", "kick")])

    def test_stem_flp_contains_only_its_role(self):
        captured = {}
        real_build = pipeline.arrangement_build.build

        def spy(arrangement, base_dir=None, path_map=None, workspace_root=None):
            captured[Path(arrangement["output_flp"]).name] = arrangement
            return real_build(arrangement, base_dir=base_dir, path_map=path_map, workspace_root=workspace_root)

        with mock.patch.object(pipeline.arrangement_build, "build", spy):
            self.run_pipeline(FakeRenderer(self.plan), stems=True)
        self.assertEqual([p["id"] for p in captured["stem-arp.flp"]["new_patterns"]], ["arp"])
        self.assertEqual({c["id"] for c in captured["stem-arp.flp"]["clips"]}, {"arp-5"})
        self.assertEqual(len(captured["mix.flp"]["new_patterns"]), 6)


class TestDefaults(unittest.TestCase):
    OK = '"System","4","Services","0","10 K"\n"explorer.exe","5","Console","1","10 K"\n'
    WITH_FL = OK + '"FL64.exe","99","Console","1","900 K"\n'
    CASES = [("", True), ("garbage\nnot csv at all\n", True), ('"a","b"\n', True), (OK, False), (WITH_FL, True)]

    def fake_tasklist(self, stdout):
        return mock.patch.object(render.subprocess, "run",
                                 return_value=subprocess.CompletedProcess([], 0, stdout=stdout))

    def check_cases(self):
        for stdout, expected in self.CASES:
            with self.fake_tasklist(stdout):
                self.assertEqual(render.fl_is_running(), expected, stdout)
        for error in (OSError("no tasklist"), subprocess.CalledProcessError(1, "tasklist")):
            with mock.patch.object(render.subprocess, "run", side_effect=error):
                self.assertTrue(render.fl_is_running())

    def test_local_strict_parser(self):
        with mock.patch.object(render, "_load_spr", return_value=None):
            self.check_cases()
            with self.fake_tasklist(self.OK) as run:
                render.fl_is_running()
            self.assertTrue(run.call_args.args[0][0].lower().endswith("tasklist.exe"))
            self.assertIn("System32", run.call_args.args[0][0])

    def test_shared_check_from_saved_project_render(self):
        spr = render._load_spr()
        if spr is None:
            self.skipTest("vendored render module not importable")
        self.check_cases()
        with mock.patch.object(spr, "_require_windows_fl_closed", side_effect=RuntimeError("refused")):
            self.assertTrue(render.fl_is_running())


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FakeJob:
    def __init__(self, status, *, exit_observed=False, may_run=False, wav=None, error=None):
        self.job_id, self.status, self.error = "render-fake", status, error
        self.application_exit_observed, self.renderer_may_be_running = exit_observed, may_run
        self.result = SimpleNamespace(path=wav) if wav else None
        self.process_return_code = 0 if status == "completed" else None

    @property
    def terminal(self):
        return self.status in render.TERMINAL_STATUSES


class FakeJobs:
    """Scripted jobs manager: wait() advances a fake clock and never really sleeps."""

    def __init__(self, clock, finish_at=None, final=None, cancel_delay=None, cancelled=None):
        self.clock, self.finish_at, self.final = clock, finish_at, final
        self.cancel_delay, self.cancelled = cancel_delay, cancelled
        self.cancel_at = None
        self.job = FakeJob("rendering", may_run=True)
        self.waits: list[tuple[float, float]] = []  # (clock before the wait, timeout)
        self.calls: list = []

    def start(self, request):
        self.calls.append(("start", request.timeout_seconds))
        return self.job

    def _state(self):
        if self.cancel_at is not None and self.cancelled and self.clock.now >= self.cancel_at:
            self.job = self.cancelled
        elif self.finish_at is not None and self.clock.now >= self.finish_at:
            self.job = self.final
        return self.job

    def wait(self, job_id, *, timeout=30.0):
        self.waits.append((self.clock.now, timeout))
        self.clock.now += timeout
        if not self._state().terminal:
            raise TimeoutError()
        return self.job

    def status(self, job_id):
        return self._state()

    def cancel(self, job_id):
        self.calls.append("cancel")
        if self.cancel_delay is not None:
            self.cancel_at = self.clock.now + self.cancel_delay
        return self.job

    def shutdown(self, *, wait=True):
        self.calls.append(("shutdown", wait))


class TestNativeRender(unittest.TestCase):
    def render(self, jobs, clock):
        spr = SimpleNamespace(SavedProjectRenderJobs=lambda: jobs,
                              SavedProjectRenderRequest=lambda **kw: SimpleNamespace(**kw))
        with mock.patch.object(render, "_load_spr", return_value=spr):
            return render.native_render(Path("x.flp"), Path("out"), clock=clock)

    def unknown(self, info):
        return render.unknown_state(info["status"], info["renderer_may_be_running"],
                                       info["application_exit_observed"])

    def test_normal_completion(self):
        clock = Clock()
        jobs = FakeJobs(clock, finish_at=45, final=FakeJob("completed", exit_observed=True, wav="out/render/x.wav"))
        info = self.render(jobs, clock)
        self.assertEqual((info["status"], info["wav"], info["return_code"], info["job_id"]),
                         ("completed", "out/render/x.wav", 0, "render-fake"))
        self.assertEqual((info["application_exit_observed"], info["renderer_may_be_running"]), (True, False))
        self.assertFalse(self.unknown(info))
        self.assertIn(("shutdown", True), jobs.calls)
        self.assertNotIn("cancel", jobs.calls)

    def test_failed_job_with_confirmed_exit(self):
        clock = Clock()
        jobs = FakeJobs(clock, finish_at=5, final=FakeJob("failed", exit_observed=True, error="boom"))
        info = self.render(jobs, clock)
        self.assertEqual((info["status"], info["wav"], info["error"]), ("failed", None, "boom"))
        self.assertFalse(self.unknown(info))
        self.assertIn(("shutdown", True), jobs.calls)

    def test_deadline_then_cancel_confirmed(self):
        clock = Clock()
        jobs = FakeJobs(clock, cancel_delay=3, cancelled=FakeJob("cancelled", exit_observed=True))
        info = self.render(jobs, clock)
        self.assertEqual(info["status"], "cancelled")
        self.assertIn("cancel", jobs.calls)
        self.assertFalse(self.unknown(info))
        self.assertIn(("shutdown", True), jobs.calls)
        self.assertGreaterEqual(clock.now, render.RENDER_LIMIT_S)

    def test_deadline_and_never_terminal_is_unknown_within_bounded_time(self):
        clock = Clock()
        jobs = FakeJobs(clock)
        info = self.render(jobs, clock)
        self.assertEqual(info["status"], "rendering")
        self.assertTrue(self.unknown(info))
        self.assertIn(("shutdown", False), jobs.calls)
        self.assertLessEqual(clock.now, render.RENDER_LIMIT_S + render.CANCEL_SETTLE_S + 1e-6)

    def test_wait_never_exceeds_the_remaining_budget(self):
        clock = Clock()
        jobs = FakeJobs(clock)
        with mock.patch.object(render, "RENDER_LIMIT_S", 50.0):
            self.render(jobs, clock)
        before_cancel = [w for w in jobs.waits if w[0] < 50]
        self.assertEqual([t for _, t in before_cancel], [20, 20, 10])
        for at, timeout in jobs.waits:
            self.assertLessEqual(at + timeout, 50.0 + (render.CANCEL_SETTLE_S if (at, timeout) not in before_cancel else 0))

    def test_exception_after_start_is_reported_as_unknown_and_does_not_block(self):
        clock = Clock()
        jobs = FakeJobs(clock)
        jobs.wait = mock.Mock(side_effect=ValueError("broken manager"))
        info = self.render(jobs, clock)
        self.assertTrue(info["renderer_may_be_running"])
        self.assertIn("broken manager", info["error"])
        self.assertIn(("shutdown", False), jobs.calls)


class TestCli(unittest.TestCase):
    def exit_code(self, status):
        with mock.patch.object(pipeline, "run", return_value={"status": status}), \
                mock.patch.object(pipeline, "summary_lines", return_value=["x"]), \
                mock.patch("builtins.print"):
            return pipeline.main(["plan.json", "out"])

    def test_exit_codes(self):
        self.assertEqual(self.exit_code("ok"), 0)
        self.assertEqual(self.exit_code("needs_attention"), 2)
        for status in ("rejected", "blocked_fl_running", "render_failed", "render_unknown"):
            self.assertEqual(self.exit_code(status), 3)

    def test_stems_flag_is_passed(self):
        with mock.patch.object(pipeline, "run", return_value={"status": "ok"}) as run, \
                mock.patch.object(pipeline, "summary_lines", return_value=[]), mock.patch("builtins.print"):
            pipeline.main(["plan.json", "out", "--stems"])
        self.assertTrue(run.call_args.kwargs["stems"])


if __name__ == "__main__":
    unittest.main()
