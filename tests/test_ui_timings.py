"""Synthetic local JSONL only."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import tempfile
from unittest import TestCase

from scripts import ui_timings as timing


class UITimings(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.root / "pilot/decisions.jsonl"
        self.log.parent.mkdir()

    def write(self, *rows):
        self.log.write_text("".join(json.dumps(row)+"\n" for row in rows),encoding="utf-8-sig")

    def test_strict_offline_recheck_exit_status(self):
        from scripts import benchmark_rogue_ui as bench
        from unittest.mock import patch
        cfg = self.root/"local.json"
        cfg.write_text("{}", encoding="utf8")
        argv = ["benchmark","--config",str(cfg),"--screens",str(self.root)]
        for strict, issue in ((True,None),(True,"invalid"),(True,"differences"),
                              (False,"differences"),(False,"info_errors")):
            counts = {k:int(k==issue) for k in ("invalid","differences","info_errors")}
            with self.subTest(strict=strict,issue=issue), patch.object(
                    bench.sys,"argv",argv+(["--strict"] if strict else [])), patch.object(
                    bench,"measure",return_value=dict(counts=counts)) as run, redirect_stdout(io.StringIO()):
                if issue=="info_errors" or (issue and strict):
                    with self.assertRaises(SystemExit) as error:
                        bench.main()
                    self.assertEqual(error.exception.code,1)
                else:
                    bench.main()
                self.assertEqual(run.call_args.args[0].recheck,strict)

    def test_per_capture_per_step_and_no_wall_clock_subtraction(self):
        self.write(dict(step=9,page=dict(kind="map"),t="2000-01-01T00:00:00",
                        timing_ms=dict(reads=[dict(capture_ocr_settle_ms=100,parse_ms=2),
                                             dict(capture_ocr_settle_ms=300,parse_ms=6)],
                                       guide=10,route_search=60),exec=dict(ms=700)),
                   dict(step=10,page=dict(kind="map"),t="2026-12-25T00:00:00",
                        timing_ms=dict(reads=[dict(capture_ocr_settle_ms=500,parse_ms=4)],guide=None)))
        before = self.log.read_bytes()
        data = timing.summarize(self.root)
        self.assertEqual(data["total"],data["pages"]["map"])
        row = data["total"]
        self.assertEqual((row["steps"],row["reads"],row["rereads"]),(2,3,1))
        m = row["metrics"]
        self.assertEqual(m["capture"],dict(n=3,missing=0,p50=300,p95=480))
        self.assertEqual(m["parse"]["p50"],4)
        self.assertEqual(m["step_read"]["p50"],456)
        self.assertEqual(m["rereads"]["p95"],.95)
        self.assertEqual(m["guide"],dict(n=1,missing=0,p50=10,p95=10))
        self.assertEqual(m["route_search"]["p50"],60)
        self.assertEqual(m["exec"]["p50"],700)
        self.assertEqual(before,self.log.read_bytes())

    def test_reply_to_first_input_does_not_conflate_loading_or_missing_device_marks(self):
        self.write(dict(step=1, exec=dict(ms=6543, dispatch_to_input_ms=41),
                        timing_ms=dict(proposal_save=12, reply_to_dispatch=152.6, reply_to_input=193.6)),
                   dict(step=2, exec=dict(ms=23), timing_ms=dict(reply_to_dispatch=307)))
        data = timing.summarize(self.log)["total"]["metrics"]
        self.assertEqual(data["reply_to_input"], dict(n=1, missing=0, p50=193.6, p95=193.6))
        self.assertEqual(data["dispatch_to_input"]["p50"], 41)
        self.assertEqual(data["proposal_save"]["p50"], 12)
        self.assertEqual(data["reply_to_dispatch"]["n"], 2)

    def test_recognition_subtotals_are_not_extra_read_time(self):
        from guide.latency import report
        rows = [dict(step=1,page=dict(kind="map"),timing_ms=dict(reads=[
                    dict(capture_ocr_settle_ms=100,parse_ms=2,grab_ms=19,ocr_ms=38,info_ms=33,
                         poll_sleep_ms=7,captures=2)])),
                dict(step=2,page=dict(kind="map"),timing_ms=dict(reads=[
                    dict(capture_ocr_settle_ms=80,parse_ms=1)]))]
        self.write(*rows)
        data = timing.summarize(self.log)["total"]["metrics"]
        self.assertEqual(data["step_read"]["p50"],91.5)
        result = report(rows)
        self.assertEqual(result["counts"]["overlay_rechecks"],1)
        for key, ms in (("grab",19),("ocr",38),("info",33)):
            self.assertEqual(data[key]["p50"],ms)
            self.assertEqual(data[key]["n"],1)
            self.assertEqual(result["ms"]["map"][key]["median"],ms)

    def test_unknown_old_and_partial_measurements_are_not_zeros(self):
        self.write(dict(step=1,exec=dict(ms=0)),dict(step=2,timing_ms=dict(reads=[])),
                   dict(step=3,exec=dict(ms=None),timing_ms=dict(reads=[
                       {"capture_ocr_settle_ms":0}, {"parse_ms":4}, {"parse_ms":-1}, None],
                       guide=float("nan"),route_search=True)))
        with self.log.open("ab") as out:
            out.write(b"null\n{bad}\n{\x80\n{\"step\":")
        data = timing.summarize(self.log.parent)
        self.assertEqual(data["invalid_lines"],4)
        row = data["pages"]["unknown"]
        self.assertEqual((row["steps"],row["untimed"],row["no_reads"]),(3,1,2))
        m = row["metrics"]
        self.assertEqual(m["exec"],dict(n=1,missing=1,p50=0,p95=0))
        for key in ("guide","route_search","step_read"):
            self.assertEqual(m[key],dict(n=0,missing=1,p50=None,p95=None))
        self.assertEqual(m["parse"]["missing"],3)
        self.assertEqual(m["capture"]["n"],1)

    def test_step_window_and_page_filters_in_json_cli(self):
        self.write(*(dict(step=i,page=dict(kind=p),exec=dict(ms=i))
                     for i,p in enumerate(["loot","map","loot","shop","map"],1680)))
        output = io.StringIO()
        with redirect_stdout(output):
            timing.main([str(self.log),"--from-step","1681","--to-step","1683",
                         "--page","map","--page","shop","--json"])
        data = json.loads(output.getvalue())
        self.assertEqual((data["first_step"],data["last_step"]),(1681,1683))
        self.assertEqual(set(data["pages"]),{"map","shop"})
        self.assertEqual(data["total"]["metrics"]["exec"]["p50"],1682)
        self.assertEqual(timing.summarize(self.log,from_step=9999)["total"]["steps"],0)

    def test_invalid_step_range_and_missing_file(self):
        with redirect_stderr(io.StringIO()):
            for options in (["--from-step","2","--to-step","1"],["--from-step","-1"],[]):
                with self.assertRaises(SystemExit):
                    timing.main([str(self.log),*options])

    def test_empty_selection_in_plain_text(self):
        self.write(dict(step=1))
        output = io.StringIO()
        with redirect_stdout(output):
            timing.main([str(self.log), "--from-step", "2"])
        self.assertIn("没有匹配的步骤", output.getvalue())
