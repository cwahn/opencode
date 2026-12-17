"""Hermetic provider tests; no GitHub, launchd, or real home directory."""

from datetime import datetime, timezone
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError
import zipfile


loader = SourceFileLoader("opencode_rebuild", str(Path(__file__).with_name("opencode-rebuild")))
provider = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(provider)

HEAD = "a" * 40
NEW_HEAD = "b" * 40
LATEST = "2.5.2"
TARGET = LATEST + "+local"

# Trimmed from GET /repos/cwahn/opencode/actions/runs/50013144316/attempts/1/jobs.
UNASSIGNED_JOBS = json.loads("""{"jobs":[
  {"name":"build","runner_name":"","completed_at":"2026-12-17T08:59:47Z","conclusion":"cancelled","steps":[]},
  {"name":"attest","runner_name":null,"completed_at":"2026-12-17T08:59:48Z","conclusion":"skipped","steps":[]}
]}""")


def run(run_id=1, head=HEAD, version=LATEST, status="completed", conclusion="success"):
    return {
        "id": run_id,
        "run_attempt": 1,
        "head_sha": head,
        "display_title": f"local-build v{version}",
        "created_at": "2026-12-12T00:00:00Z",
        "updated_at": "2026-12-17T08:59:48Z",
        "status": status,
        "conclusion": conclusion,
        "html_url": f"https://github.com/cwahn/opencode/actions/runs/{run_id}",
    }


def jobs_with_step(step, conclusion="failure"):
    return {"jobs": [dict(UNASSIGNED_JOBS["jobs"][0], runner_name="GitHub Actions 1", conclusion=conclusion,
                          steps=[{"name": step, "conclusion": conclusion}])]}


def jobs_interrupted_at(step, job_conclusion="timed_out"):
    job = jobs_with_step(step, "cancelled")["jobs"][0]
    job.update(id=123, conclusion=job_conclusion)
    job["steps"][0].update(status="completed", started_at="2026-12-17T06:59:47Z",
                           completed_at="2026-12-17T08:59:46Z")
    return {"jobs": [job]}


class PureLogicTest(unittest.TestCase):
    def test_version_parsing(self):
        self.assertEqual(provider.core_version("2.5.1"), "2.5.1")
        self.assertEqual(provider.core_version(TARGET), LATEST)
        self.assertEqual(provider.local_version(TARGET), TARGET)
        for invalid in (None, True, "v2.5.1", "2.5.1\n", "2.5.1+LOCAL", "../2.5.1", "2.5.1-beta"):
            with self.subTest(invalid=invalid), self.assertRaises(provider.Problem):
                provider.core_version(invalid)
        with self.assertRaises(provider.Problem):
            provider.local_version(LATEST)

    def test_release_parsing(self):
        self.assertEqual(provider.parse_release({"version": LATEST, "metadata": {"package": "@opencode/cli"}}), LATEST)
        for data in ({}, {"version": LATEST}, {"version": TARGET, "metadata": {"package": "@opencode/cli"}}):
            with self.subTest(data=data), self.assertRaises(provider.Problem):
                provider.parse_release(data)

    def test_run_matches_exact_title_and_head_and_prefers_newest(self):
        newest = dict(run(2), created_at="2026-12-12T00:02:00Z")
        wrongs = [run(4, head=NEW_HEAD), run(5, version="2.5.20")]
        self.assertEqual(provider.newest_run([newest, *wrongs, run()], LATEST, HEAD), newest)
        self.assertEqual(provider.newest_run([run(), run(2)], LATEST, HEAD)["id"], 2)
        self.assertIsNone(provider.newest_run(wrongs, LATEST, HEAD))

    def test_run_mapping(self):
        self.assertEqual(provider.run_state(None), "absent")
        for status, conclusion, expected in (
            ("queued", None, "building"),
            ("in_progress", None, "building"),
            ("completed", "success", "success"),
            ("completed", "failure", "classify"),
            ("completed", "cancelled", "classify"),
        ):
            with self.subTest(status=status, conclusion=conclusion):
                self.assertEqual(provider.run_state(run(status=status, conclusion=conclusion)), expected)

    def test_classifies_completed_job_failures(self):
        classify = provider.classify_failure
        self.assertEqual(classify(UNASSIGNED_JOBS["jobs"]), ("transient", None))
        self.assertEqual(classify([]), ("transient", None))
        self.assertEqual(classify(jobs_with_step("Apply carry")["jobs"]), ("patch", "Apply carry"))
        for step in ("Typecheck and test", "Build darwin-arm64", "Verify binary"):
            self.assertEqual(classify(jobs_with_step(step)["jobs"]), ("build", step))
        for step in ("Check out upstream", "./.github/actions/setup-bun", "Upload binary and checksum"):
            self.assertEqual(classify(jobs_with_step(step)["jobs"]), ("transient", None))
        for conclusion in ("cancelled", "timed_out", "startup_failure", "stale"):
            self.assertEqual(classify(jobs_with_step("Build darwin-arm64", conclusion)["jobs"]),
                             ("transient", None))
        lost = dict(UNASSIGNED_JOBS["jobs"][0], runner_name="GitHub Actions 1", conclusion="failure", steps=[])
        self.assertEqual(classify([lost]), ("transient", None))
        self.assertEqual(classify([*jobs_with_step("Build darwin-arm64", "success")["jobs"],
                                   dict(lost, name="attest")]), ("transient", None))

    def test_timeout_requires_runner_and_started_and_finished_owned_step(self):
        classify = provider.classify_failure
        for step in ("Apply carry", "Typecheck and test", "Build darwin-arm64", "Verify binary"):
            self.assertEqual(classify(jobs_interrupted_at(step)["jobs"]), ("timeout", step))
        self.assertEqual(classify(jobs_interrupted_at("Check out upstream")["jobs"]), ("transient", None))
        self.assertEqual(classify(jobs_interrupted_at("Build darwin-arm64", "cancelled")["jobs"]),
                         ("transient", None))
        job = jobs_interrupted_at("Build darwin-arm64")["jobs"][0]
        self.assertEqual(classify([dict(job, runner_name="")]), ("transient", None))
        for field in ("started_at", "completed_at"):
            step = dict(job["steps"][0], **{field: None})
            self.assertEqual(classify([dict(job, steps=[step])]), ("transient", None))

    def test_rerun_backoff_and_cap(self):
        candidate = run(50013144316, conclusion="failure")
        completed = datetime(2026, 12, 17, 8, 59, 48, tzinfo=timezone.utc).timestamp()
        for attempt, delay in enumerate((900, 3600, 10800), start=1):
            self.assertEqual(provider.next_rerun_at(dict(candidate, run_attempt=attempt),
                                                   UNASSIGNED_JOBS["jobs"]), completed + delay)
        self.assertIsNone(provider.next_rerun_at(dict(candidate, run_attempt=4), UNASSIGNED_JOBS["jobs"]))
        self.assertEqual(provider.next_rerun_at(candidate, []), completed + 900)

    def test_no_run_dispatch_retry_budget(self):
        self.assertEqual(provider.dispatch_decision({}, 1000), "initial")
        first = {"at": 100, "attempts": 1}
        self.assertEqual(provider.dispatch_decision(first, 999), "wait")
        self.assertEqual(provider.dispatch_decision(first, 1000), "retry")
        self.assertEqual(provider.dispatch_decision(dict(first, attempts=2), 1000), "fail")

    def test_missing_artifact_dispatch_retry_budget(self):
        self.assertEqual(provider.dispatch_decision({"at": 1, "attempts": 2}, 100, "1/1"), "artifact")
        pending = {"at": 100, "artifact_run": "1/1"}
        self.assertEqual(provider.dispatch_decision(pending, 200, "1/1"), "wait")
        self.assertEqual(provider.dispatch_decision(pending, 1000, "1/1"), "fail")
        self.assertEqual(provider.dispatch_decision(pending, 200, "2/1"), "fail")
        self.assertEqual(provider.dispatch_decision(pending, 1000), "fail")

    def test_artifact_must_match_and_be_unexpired(self):
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        name = provider.artifact_name(TARGET)
        item = dict(name=name, expired=False, expires_at="2026-12-13T00:00:00Z")
        self.assertTrue(provider.artifact_available([item], name, now))
        for wrong in (dict(item, expired=True), dict(item, expires_at="2026-12-12T00:00:00Z"),
                      dict(item, name=provider.artifact_name("2.5.1+local"))):
            self.assertFalse(provider.artifact_available([wrong], name, now))


class ProviderTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name)
        self.rebuild = provider.Provider(home / "state", home)

    @patch.object(provider, "api")
    @patch.object(provider, "urlopen")
    def test_idle_uses_curl_distribution_and_shared_cache(self, http, api):
        body = json.dumps({"version": "2.5.1", "metadata": {"package": "@opencode/cli"}}).encode()
        http.return_value.__enter__.return_value = io.BytesIO(body)
        self.assertEqual(self.rebuild.status("2.5.1+local"), provider.result("idle", "2.5.1"))
        self.assertEqual(self.rebuild.status("2.5.1"), provider.result("idle", "2.5.1"))
        http.assert_called_once()
        request = http.call_args.args[0]
        self.assertEqual(request.full_url, "https://opencode.ai/update/api/latest/cli/npm?current=2.5.1")
        self.assertEqual(request.get_header("User-agent"), "opencode/latest/2.5.1/cli")
        self.assertEqual(http.call_args.kwargs, {"timeout": 5})
        api.assert_not_called()

    @patch.object(provider, "urlopen", side_effect=URLError("offline"))
    def test_upstream_error_is_cached_but_kick_forces_a_refresh(self, http):
        with patch.object(provider.time, "time", return_value=100) as clock:
            self.assertEqual(self.rebuild.status("2.5.1")["state"], "error")
            clock.return_value = 159
            self.assertEqual(self.rebuild.status("2.5.1")["state"], "error")
            self.assertEqual(http.call_count, 1)
            clock.return_value = 160
            self.assertEqual(self.rebuild.status("2.5.1")["state"], "error")
            self.assertEqual(http.call_count, 2)
            self.assertEqual(self.rebuild.status("2.5.1", force=True)["state"], "error")
            self.assertEqual(http.call_count, 3)

    @patch.object(provider, "upstream_latest", return_value="2.5.1")
    def test_success_cache_lasts_ten_minutes(self, http):
        with patch.object(provider.time, "time", return_value=100) as clock:
            for now, calls in ((100, 1), (699, 1), (700, 2)):
                clock.return_value = now
                self.assertEqual(self.rebuild.status("2.5.1")["state"], "idle")
                self.assertEqual(http.call_count, calls)

    @patch.object(provider, "upstream_latest", return_value=LATEST)
    @patch.object(provider.subprocess, "run")
    def test_dispatch_records_pending_first_and_new_head_starts_fresh(self, command, _http):
        def respond(args, **kwargs):
            self.assertEqual(args[0], provider.GH)
            self.assertEqual(kwargs["env"]["GH_PROMPT_DISABLED"], "1")
            self.assertEqual(kwargs["env"]["GH_NO_UPDATE_NOTIFIER"], "1")
            self.assertEqual(kwargs["timeout"], 5)
            if args[-1].endswith("/branches/local-build"):
                return subprocess.CompletedProcess(args, 0, json.dumps({"commit": {"sha": self.head}}), "")
            if "/runs?" in args[-1]:
                return subprocess.CompletedProcess(args, 0, '{"workflow_runs":[]}', "")
            if args[-1].endswith("/git/ref/tags/v" + LATEST):
                return subprocess.CompletedProcess(args, 0, '{}', "")
            self.assertEqual(args[1:], ["workflow", "run", "local-build.yml", "-R", "cwahn/opencode",
                                       "--ref", "local-build", "-f", "version=" + LATEST])
            self.assertEqual(self.rebuild.load("pending.json")[f"{LATEST}/{self.head}"]["attempts"], 1)
            return subprocess.CompletedProcess(args, 0, "", "")

        command.side_effect = respond
        self.head = HEAD
        first = self.rebuild.status("2.5.1")
        self.assertEqual((first["state"], first["message"]), ("building", "dispatched"))
        waiting = self.rebuild.status("2.5.1")
        self.assertEqual(waiting["state"], "building")
        self.assertIn("waiting", waiting["message"])
        self.head = NEW_HEAD
        self.assertEqual(self.rebuild.status("2.5.1")["message"], "dispatched")

    @patch.object(provider, "upstream_latest", return_value=LATEST)
    @patch.object(provider, "gh")
    def test_dry_run_never_dispatches_or_kicks(self, gh, _http):
        self.rebuild.dry_run = True
        with patch.object(self.rebuild, "branch_head", return_value=HEAD), \
             patch.object(self.rebuild, "matching_run", return_value=None) as match, \
             patch.object(self.rebuild, "confirm_tag") as tag, \
             patch.object(self.rebuild, "has_artifact", return_value=True), \
             patch.object(provider.subprocess, "run") as command:
            self.assertEqual(self.rebuild.status("2.5.1")["message"], "would dispatch")
            tag.assert_called_once_with(LATEST)
            self.assertEqual(self.rebuild.load("pending.json"), {})
            match.return_value = run()
            self.assertEqual(self.rebuild.status("2.5.1")["message"], "would kickstart download")
            command.assert_not_called()
        gh.assert_not_called()

    @patch.object(provider, "upstream_latest", return_value=LATEST)
    @patch.object(provider.subprocess, "run")
    def test_failed_run_is_final_and_auth_error_is_reported(self, command, _http):
        candidate = dict(run(conclusion="cancelled"), run_attempt=3)
        with patch.object(self.rebuild, "branch_head", return_value=HEAD), \
             patch.object(self.rebuild, "matching_run", return_value=candidate), \
             patch.object(provider, "api") as api:
            for step, message in (
                ("Apply carry", f"patches don't apply to v{LATEST}; they need updating"),
                ("Verify binary", f"patched build for v{LATEST} failed at Verify binary"),
            ):
                api.return_value = jobs_with_step(step)
                failed = self.rebuild.status("2.5.1")
                self.assertEqual(failed, provider.result("failed", LATEST, TARGET, message, candidate["html_url"]))
                api.assert_called_with("repos/cwahn/opencode/actions/runs/1/attempts/3/jobs")
            command.assert_not_called()
        command.return_value = subprocess.CompletedProcess([], 1, "", "HTTP 401")
        self.assertEqual(self.rebuild.status("2.5.1")["message"], "gh auth unavailable")

    @patch.object(provider, "gh")
    @patch.object(provider, "api")
    def test_confirmed_timeout_is_final_without_requesting_a_rerun(self, api, gh):
        candidate = run(conclusion="cancelled")
        step = "Build darwin-arm64"
        jobs_endpoint = "repos/cwahn/opencode/actions/runs/1/attempts/1/jobs"
        check_endpoint = "repos/cwahn/opencode/check-runs/123/annotations"
        final = provider.result("failed", LATEST, TARGET, f"patched build for v{LATEST} timed out at {step}",
                                candidate["html_url"])
        api.return_value = jobs_interrupted_at(step)
        self.assertEqual(self.rebuild.failed_run(LATEST, HEAD, candidate), final)
        api.assert_called_once_with(jobs_endpoint)

        # tableau/tableau-mcp job 148962802271 reported cancelled at both levels.
        api.reset_mock()
        api.side_effect = [jobs_interrupted_at(step, "cancelled"),
                           [{"annotation_level": "failure",
                             "message": "The job has exceeded the maximum execution time of 6h0m0s"}]]
        self.assertEqual(self.rebuild.failed_run(LATEST, HEAD, candidate), final)
        self.assertEqual([call.args[0] for call in api.call_args_list], [jobs_endpoint, check_endpoint])
        gh.assert_not_called()
        self.assertEqual(self.rebuild.load("pending.json"), {})

    @patch.object(provider, "api")
    @patch.object(provider, "gh")
    def test_ambiguous_cancellation_remains_transient_and_respects_attempt_cap(self, gh, api):
        step = "Build darwin-arm64"
        jobs = jobs_interrupted_at(step, "cancelled")
        candidate = run(conclusion="cancelled")
        at = provider.next_rerun_at(candidate, jobs["jobs"])
        self.rebuild.root.mkdir()
        with patch.object(provider.time, "time", return_value=at - 1):
            api.side_effect = [jobs, [{"annotation_level": "failure", "message": "The operation was canceled."}]]
            status = self.rebuild.failed_run(LATEST, HEAD, candidate)
            self.assertEqual(status["state"], "building")
            self.assertIn("retrying at", status["message"])
            api.side_effect = [jobs, provider.Problem("gh request timed out")]
            status = self.rebuild.failed_run(LATEST, HEAD, dict(candidate, run_attempt=4))
            self.assertEqual(status["state"], "failed")
            self.assertEqual(status["message"], "GitHub couldn't run the build after 4 attempts; see run")
        gh.assert_not_called()

    @patch.object(provider, "upstream_latest", return_value=LATEST)
    @patch.object(provider, "api", return_value=UNASSIGNED_JOBS)
    @patch.object(provider, "gh")
    def test_rerun_waits_and_dedupes_then_stops_after_attempt_four(self, gh, api, _http):
        candidate = run(50013144316, conclusion="failure")
        at = provider.next_rerun_at(candidate, UNASSIGNED_JOBS["jobs"])
        def status():
            return self.rebuild.status("2.5.1")

        with patch.object(self.rebuild, "branch_head", return_value=HEAD), \
             patch.object(self.rebuild, "matching_run", return_value=candidate) as match, \
             patch.object(provider.time, "time", return_value=at - 1) as clock:
            hhmm = datetime.fromtimestamp(at).strftime("%H:%M")
            self.assertEqual(status()["message"], f"GitHub couldn't start the build; retrying at {hhmm}")
            self.assertEqual(status()["state"], "building")
            api.assert_called_with("repos/cwahn/opencode/actions/runs/50013144316/attempts/1/jobs")
            gh.assert_not_called()
            clock.return_value = at
            self.rebuild.dry_run = True
            self.assertEqual(status()["message"], f"GitHub couldn't start the build; would rerun at {hhmm}")
            gh.assert_not_called()
            self.rebuild.dry_run = False

            def rerun(*args):
                self.assertEqual(args, ("run", "rerun", "50013144316", "-R", "cwahn/opencode"))
                retry = self.rebuild.load("pending.json")[f"{LATEST}/{HEAD}"]["rerun"]
                self.assertEqual(retry, {"run": "50013144316/1", "at": at + provider.PENDING_TTL})

            gh.side_effect = rerun
            self.assertIn("rerun requested", status()["message"])
            clock.return_value += provider.PENDING_TTL * 2
            self.assertIn("rerun requested", status()["message"])
            gh.assert_called_once()
            match.return_value = None
            self.assertIn("waiting for GitHub", status()["message"])
            gh.assert_called_once()
            match.return_value = dict(candidate, run_attempt=4)
            self.assertEqual(status(), provider.result("failed", LATEST, TARGET,
                             "GitHub couldn't run the build after 4 attempts; see run", candidate["html_url"]))
            api.assert_called_with("repos/cwahn/opencode/actions/runs/50013144316/attempts/4/jobs")
            gh.assert_called_once()

    @patch.object(provider, "api", return_value=UNASSIGNED_JOBS)
    @patch.object(provider, "gh", side_effect=provider.Problem("gh request timed out"))
    def test_unconfirmed_rerun_waits_before_trying_again(self, gh, _api):
        candidate = dict(run(conclusion="failure"), run_attempt=2)
        at = provider.next_rerun_at(candidate, UNASSIGNED_JOBS["jobs"])
        self.rebuild.root.mkdir()
        with patch.object(provider.time, "time", return_value=at) as clock:
            self.assertIn("retrying at", self.rebuild.failed_run(LATEST, HEAD, candidate)["message"])
            self.rebuild.failed_run(LATEST, HEAD, candidate)
            gh.assert_called_once()
            clock.return_value += provider.PENDING_TTL
            self.rebuild.failed_run(LATEST, HEAD, candidate)
            self.assertEqual(gh.call_count, 2)

    @patch.object(provider, "upstream_latest")
    def test_locked_status_returns_cached_snapshot_without_refresh(self, http):
        with self.rebuild.locked() as locked:
            self.assertTrue(locked)
            cached = provider.result("ready", LATEST, TARGET)
            self.rebuild.save("state.json", {"status": cached})
            self.assertEqual(self.rebuild.status("2.5.1"), cached)
        http.assert_not_called()

    @patch.object(provider.subprocess, "run")
    @patch.object(provider, "gh")
    def test_fetch_checks_digest_and_attestation_before_running_binary(self, gh, command):
        candidate = run()
        events = []

        def gh_call(*args, **_kwargs):
            if args[:2] == ("run", "download"):
                events.append("download")
                self.assertIn(provider.artifact_name(TARGET), args)
                root = Path(args[args.index("-D") + 1])
                binary = root / "source"
                binary.write_bytes(b"test executable")
                with zipfile.ZipFile(root / "opencode.zip", "w") as archive:
                    archive.write(binary, "opencode")
                    archive.writestr("opencode.sha256", provider.digest(binary) + "  opencode\n")
                return
            self.assertEqual(args[:2], ("attestation", "verify"))
            self.assertIn("--deny-self-hosted-runners", args)
            self.assertEqual(args[args.index("--source-digest") + 1], HEAD)
            self.assertEqual(args[args.index("--source-ref") + 1], "refs/heads/local-build")
            self.assertEqual(args[args.index("--signer-workflow") + 1],
                             "cwahn/opencode/.github/workflows/local-build.yml")
            events.append("attest")

        def execute(args, **_kwargs):
            if args[0] == "/usr/bin/codesign":
                binary = Path(args[-1])
                if args[1:-1] == ["--verify", "--strict"]:
                    events.append("verify signature")
                    return subprocess.CompletedProcess(args, binary.read_bytes() != b"signed executable")
                self.assertEqual(args[1:-1], ["--force", "--sign", "-"])
                events.append("sign")
                binary.write_bytes(b"signed executable")
                return subprocess.CompletedProcess(args, 0)
            self.assertEqual(args[1:], ["--version"])
            self.assertEqual(Path(args[0]), self.rebuild.staged_path(TARGET))
            self.assertEqual(Path(args[0]).read_bytes(), b"signed executable")
            events.append("version")
            return subprocess.CompletedProcess(args, 0, f"opencode v{TARGET}\n", "")

        gh.side_effect, command.side_effect = gh_call, execute
        with self.rebuild.locked():
            self.rebuild.save("state.json", {"status": provider.result("building", LATEST, TARGET, "downloading")})
        with patch.object(self.rebuild, "branch_head", return_value=HEAD), \
             patch.object(self.rebuild, "matching_run", return_value=candidate):
            self.rebuild.fetch()
            state = self.rebuild.load("state.json")
            self.assertNotEqual(state["staged"]["sha"], state["staged"]["attested_sha"])
            self.assertEqual(state["staged"]["sha"], provider.digest(self.rebuild.staged_path(TARGET)))
            self.assertEqual(self.rebuild.decide(state, "2.5.1", LATEST)["state"], "ready")
            self.rebuild.staged_path(TARGET).write_bytes(b"tampered")
            with self.assertRaisesRegex(provider.Problem, "not staged and verified"):
                self.rebuild.install(TARGET)
        self.assertEqual(events, ["download", "attest", "verify signature", "sign", "verify signature", "version"])

    @patch.object(provider.subprocess, "run")
    def test_signature_is_left_alone_if_valid_and_rejected_if_still_invalid(self, command):
        path = self.rebuild.root / "opencode"
        command.return_value = subprocess.CompletedProcess([], 0)
        provider.ensure_signature(path)
        command.assert_called_once_with(["/usr/bin/codesign", "--verify", "--strict", str(path)],
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
        command.reset_mock()
        command.side_effect = [subprocess.CompletedProcess([], code) for code in (1, 0, 1)]
        with self.assertRaisesRegex(provider.Problem, "code signing verification failed"):
            provider.ensure_signature(path)
        self.assertEqual(command.call_count, 3)

    def stage(self, target):
        binary = self.rebuild.staged_path(target)
        binary.parent.mkdir(parents=True)
        binary.write_bytes(target.encode())
        with self.rebuild.locked():
            state = self.rebuild.load("state.json")
            state["staged"] = dict(version=target, sha=provider.digest(binary))
            self.rebuild.save("state.json", state)

    @patch.object(provider.subprocess, "run")
    def test_stock_is_not_backed_up_and_provider_backups_are_capped(self, command):
        command.return_value = subprocess.CompletedProcess([], 0, "opencode v2.5.1\n", "")
        with self.rebuild.locked():
            self.rebuild.installed.parent.mkdir(parents=True)
            self.rebuild.installed.write_bytes(b"stock")
        for core in ("2.5.2", "2.5.3", "2.5.4", "2.5.5"):
            target = core + "+local"
            self.stage(target)
            self.rebuild.install(target)
            if target == TARGET:
                self.assertNotIn("backups", self.rebuild.load("state.json"))
            self.assertEqual(self.rebuild.installed.read_bytes(), target.encode())
            self.assertEqual(self.rebuild.installed.stat().st_mode & 0o777, 0o755)
        command.assert_called_once_with([str(self.rebuild.installed), "--version"], stdin=subprocess.DEVNULL,
                                        capture_output=True, text=True, timeout=5, check=False)
        self.rebuild.install(target)
        self.assertEqual(len(list((self.rebuild.root / "backups").iterdir())), 2)
        for restored in (b"2.5.4+local", b"2.5.3+local"):
            self.rebuild.rollback()
            self.assertEqual(self.rebuild.installed.read_bytes(), restored)
        with self.assertRaisesRegex(provider.Problem, r"no \+local backup"):
            self.rebuild.rollback()

    @patch.object(provider.subprocess, "run")
    def test_hand_built_local_is_backed_up_and_rollback_skips_legacy_stock(self, command):
        command.return_value = subprocess.CompletedProcess([], 0, "opencode v2.5.1+local\n", "")
        self.rebuild.installed.parent.mkdir(parents=True)
        self.rebuild.installed.write_bytes(b"hand-built")
        self.stage(TARGET)
        self.rebuild.install(TARGET)
        state = self.rebuild.load("state.json")
        self.assertEqual([backup["version"] for backup in state["backups"]], ["2.5.1+local"])
        stock = self.rebuild.root / "backups" / "legacy"
        stock.write_bytes(b"stock")
        state["backups"].insert(0, dict(version="2.5.0", sha=provider.digest(stock), file=stock.name))
        self.rebuild.save("state.json", state)
        self.rebuild.rollback()
        self.assertEqual(self.rebuild.installed.read_bytes(), b"hand-built")
        with self.assertRaisesRegex(provider.Problem, r"no \+local backup"):
            self.rebuild.rollback()


if __name__ == "__main__":
    unittest.main()
