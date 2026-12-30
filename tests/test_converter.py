"""Offline checks. Import generated code only with all external boundaries replaced."""

import ast
import csv
import importlib
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pandas as pd
import pytest

from vg2c import convert_file, native
from vg2c.cli import main
from vg2c.emitters import Translator, files
from vg2c.emitters.translator import DEFAULT, Registry
from vg2c.generator import TEMPLATES
from vg2c.source import load, parse
from vg2c.workflow.model import Conditional, share
from vg2c.workflow.reader import normalize

ROOT = Path(__file__).parents[1]
GOLD = ROOT.parent / "NGICMPCS_CWFNCO_CSR_IAM/ICMPCS_CWFNCO_CSR_IAM.txt"
SAMPLES = (
    Path.home()
    / "OneDrive - Intel Corporation/Documents/self study resources/sqlpathfinder_vg2_examples"
)


def block(options, body=""):
    return f"<---- New Query ---->\n<OPTIONS>\n{options}\n</OPTIONS>\n{body}\n"


def tool(command):
    return block("/UTILITIES=" + command)


def build(tmp_path, text):
    source = tmp_path / "My task.txt"
    source.write_text(text, encoding="utf-8")
    return convert_file(source)


def review(project):
    docker = (project / "dockerfile").read_text()
    ops = project / "ops.py"
    source = (project / "main.py").read_text()
    tree = ast.parse(source)
    assert (" ops.py " in docker) == ops.exists()
    assert "aed.py" not in docker and not (project / "aed.py").exists()
    assert (project / "query/__init__.py").read_text() == (TEMPLATES / "query_init.py").read_text()
    for number, path in enumerate(sorted((project / "query").glob("q*.py")), 1):
        assert path.name.startswith(f"q{number:02}_")
        entrypoint = "query_" + path.stem.split("_", 1)[1]
        body = path.read_text()
        query = next(
            node
            for node in ast.parse(body).body
            if isinstance(node, ast.FunctionDef) and node.name == entrypoint
        )
        assert ast.get_source_segment(body, query.returns) == "pd.DataFrame"
        types = {"site": "str", "cfg": "dict[str, str]", "recipients": "list[str]"}
        for arg in query.args.args:
            assert ast.get_source_segment(body, arg.annotation) == types.get(
                arg.arg, "pd.DataFrame"
            )
        assert f"{entrypoint}(" in source
        assert f'@log_query("Step {number:02} [' in body
        assert 'split(",")' not in body
    assert "ng-icm-pcs-main-config:1.5" in docker
    assert "ENV DATASYNCX_ORACLE_POOL_DISABLED=1" in docker
    assert "ENV ENV_MODE=production" in docker
    for item in ("query/", "config/", "datasyncx.yaml"):
        assert f"COPY {item}" in docker or f" {item} " in docker
    assert ".env" not in docker
    assert len(list((project / ".github").rglob("*.md"))) == 4
    assert not (project / "tests").exists()
    assert not (project / "DeploymentYaml").exists()
    assert (project / ".env").read_text().splitlines() == [
        "SITE=",
        "ENV_MODE=test",
        "API_CONFIG=",
        "API_KEY=",
        "username=",
        "password=",
    ]
    for path in project.rglob("*.py"):
        if path.parent == project:
            assert path.name in docker
        text = path.read_text(encoding="utf-8")
        assert not any(
            word in text
            for word in (
                "from vg2c",
                "import vg2c",
                "CrosstabUtility",
                "SqliteReader",
                "MacroState",
                "smtplib",
                "keyring",
                r"\\\\",
            )
        ), path
        compile(text, str(path), "exec")
    assert ("import ops" in source) == ops.exists()
    calls = [
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "ops"
    ]
    definitions = ast.parse(ops.read_text()).body
    assert set(calls) <= {fn.name for fn in definitions if isinstance(fn, ast.FunctionDef)}
    assert '@email_on_exception(extra_title=f"[icmpcs-soims]{script_name}")' in source
    assert 'if __name__ == "__main__":' in source and "finally:" in source
    handler = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "handle")
    assert [arg.arg for arg in handler.args.args] == ["job_id", "context", "header", "body"]
    assert len(handler.decorator_list) == 1 and "soims_result" not in source
    assert 'return True, "Workflow completed",' in source


def test_parser_and_output_guard(tmp_path):
    text = block("/NODE=KM.MARS\n/PW=secret\n/CSV=Result.csv", "SELECT 'a=b' FROM @[]@F")
    query, copy = parse(text + tool(r'@EXEDIR@\SPFCopy.bat "a b.csv" ".\" "N"'))
    assert query.body == "SELECT 'a=b' FROM @[]@F" and "PW" not in query.options
    assert copy.args == ["a b.csv", ".\\", "N"]
    assert parse(text.split("\n", 1)[1])[0] == query
    project = build(tmp_path, text)
    assert project.name == "NGICMPCS_MY_TASK"
    assert "secret" not in (project / "query/q01_result.py").read_text()
    with pytest.raises(FileExistsError):
        convert_file(tmp_path / "My task.txt")
    with pytest.raises(ValueError, match="OPTIONS"):
        parse("unrecognized input")


def test_picker(monkeypatch, tmp_path):
    source = tmp_path / "demo.txt"
    source.write_text(block("/ENGINE=SQLite\n/CSV=local.csv", "SELECT 42"))
    monkeypatch.setattr(sys, "argv", ["vg2c"])
    monkeypatch.setattr("vg2c.cli.choose_file", lambda: str(source))
    assert main() == 0
    review(tmp_path / "NGICMPCS_DEMO")


def test_native_bridge(monkeypatch, tmp_path):
    path = tmp_path / "workflow test.VG2"
    path.write_text(
        '"UTILITIES:","U->Pre/Post Query:Y{LotForCSR}"\n/EMBED=VG2;LotForCSR\n"EXCEL:","data.csv"'
    )
    monkeypatch.setenv("SQLPATHFINDER_HOME", str(tmp_path))
    with pytest.raises(FileNotFoundError, match="SQLPATHFINDER_HOME"):
        convert_file(path)
    (tmp_path / "sqlpathfinder3.exe").touch()
    outputs = []

    def export(command, **kwargs):
        assert command[1] == str(path) and len(command) == 3
        assert command[2].startswith("/SPFSQL=") and kwargs["check"]
        out = Path(command[2].split("=", 1)[1])
        outputs.append(out)
        if len(outputs) > 1:
            out.write_text(block("/ENGINE=SQLite\n/CSV=data.csv", "select 1"))

    monkeypatch.setattr(native, "subprocess", SimpleNamespace(run=export))
    with pytest.raises(ValueError, match="nonempty"):
        convert_file(path)
    project = convert_file(path, script_name="NGICMPCS_Demo")
    assert project.name == "NGICMPCS_DEMO"
    assert (project / "query/q01_lot_for_csr.py").exists()
    assert all(not p.parent.exists() for p in outputs)


def test_sites_and_nonportable_calls(tmp_path):
    text = tool('{START-MACRO} "configsets.csv" "N"')
    for site in ["AZ", "CD", "KM", "VN"]:
        text += tool(f'{{IF-THEN}} "VAR(<<<CL_SITE>>>)" "EQS" "{site}"')
        text += tool(r'@EXEDIR@\SPFCopy.bat "a.csv" "\\' + site + r'\sh_shares\icatch\csr\out" "N"')
        text += tool("{END-IF}")
    text += tool("{END-MACRO}") + tool('Chart-In-JMP.va "junk"') + tool('FooBar.exe "arg"')
    project = build(tmp_path, text)
    review(project)
    source = (project / "main.py").read_text()
    for site in ["AZ", "CD", "KM", "VN"]:
        assert f'if site == "{site}":' in source
    assert source.count('load_site_var("CSRPATH")') == 4
    assert "CL_SITE" not in source and "configsets" not in source and "JMP" not in source
    assert (
        "legacy_win.foobar()" in source and "FooBar.exe" in (project / "legacy_win.py").read_text()
    )
    assert share(r"\\srv\ToolLog\Logs\file") == ("TOOLLOG", "file")
    assert share(r"\\srv\MMS\SignalTracer\ICMPCS\x") == ("MIPPATH", "x")
    assert share(r"\\srv\ICM_PCS\old\KM\HIST") == ("site_dir", "HIST")


@pytest.fixture
def offline(monkeypatch, tmp_path):
    data = SimpleNamespace(
        MarsReader=Mock(),
        AriesReader=Mock(),
        OracleReader=Mock(),
        email_on_exception=lambda **kwargs: lambda run: run,
    )
    mail, client, logger, helper = Mock(), Mock(), Mock(), Mock()
    config = SimpleNamespace(
        MARS={"KM": "A15_PROD_21"},
        TZONE={"KM": "+08:00"},
        CSRPATH={"KM": str(tmp_path / "csr")},
        MIPPATH={"KM": str(tmp_path / "mms")},
    )
    for name, module in {
        "datasyncx": data,
        "datasyncx.utils.send_mail": SimpleNamespace(send_msg=mail),
        "config": config,
        "utils.aed_api": SimpleNamespace(AEDAPIClient=client),
        "pylog": SimpleNamespace(icmpcslog=lambda: logger),
        "function": SimpleNamespace(Function_import=helper),
        "dotenv": SimpleNamespace(load_dotenv=Mock()),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setenv("ENV_MODE", "production")
    monkeypatch.setenv("SITE", "KM")
    monkeypatch.setenv("username", "offline")
    monkeypatch.delenv("password", raising=False)

    def load(project):
        monkeypatch.syspath_prepend(str(project))
        module = importlib.import_module("main")
        module.ICMPCS_MOUNT = str(tmp_path)
        return module

    yield SimpleNamespace(
        load=load, data=data, mail=mail, client=client, logger=logger, helper=helper
    )
    for name in list(sys.modules):
        if name in ("main", "query", "legacy_win", "ops") or name.startswith("query."):
            sys.modules.pop(name)


def test_vf_entry_point(tmp_path, offline, monkeypatch, capsys):
    app = offline.load(build(tmp_path, block("/ENGINE=SQLite\n/CSV=data.csv", "SELECT 1")))
    monkeypatch.delenv("SITE")
    with pytest.raises(RuntimeError, match="SITE is not set"):
        app.handle()
    monkeypatch.setenv("SITE", "KM")
    monkeypatch.setenv("ENV_MODE", " TEST ")
    host = tmp_path / "host"
    config = {"ICMPCS_PATH": {"KM": {"host": str(host)}}, "TZONE": {"KM": "-03:30"}}
    remote = offline.helper.return_value.import_remote_variable
    remote.side_effect = lambda module, name: config[name]
    run = Mock(return_value=(True, "done", ""))
    monkeypatch.setattr(app, "_handle", run)
    capsys.readouterr()
    assert app.handle("job", "ctx", "headers", "payload") == (True, "done", "")
    assert capsys.readouterr().out.strip() == "SOIMS_HANDLER_INVOKED"
    site_dir = host / app.script_name / "KM"
    assert run.call_args.args == ("job", "ctx", "headers", "payload")
    assert run.call_args.kwargs["site"] == "KM"
    assert run.call_args.kwargs["site_dir"] == site_dir
    assert run.call_args.kwargs["cfg"] == {"dCSR": "N", "dMWF": "N", "dATTB": "N"}
    assert [c.args for c in remote.call_args_list] == [
        ("config", "TZONE"),
        ("config", "ICMPCS_PATH"),
    ]
    assert list(tmp_path.rglob("VF_CE.txt")) == [site_dir / "VF_CE.txt"]
    assert "-03:30" in (site_dir / "VF_CE.txt").read_text()


def test_utility_files_and_sqlite(tmp_path, offline):
    text = block(
        "/ENGINE=SQLite\n/CSV=source.csv",
        "CREATE TABLE t(x); INSERT INTO t VALUES ('a;b'); SELECT x FROM t;",
    )
    text += tool('{ROWS-IN-FILE} "source.csv" "n"') + tool('{IF-THEN} "n" "GT" "0"')
    text += tool(r'@EXEDIR@\SPFZIP.va "source.csv" "result.zip" "N"')
    text += tool(r'@EXEDIR@\SPFRename.va "source.csv" "renamed.csv"')
    text += tool(r'@EXEDIR@\SPFCopy.bat "renamed.csv" "copies" "N"')
    text += tool(r'@EXEDIR@\RoboCopy.va "*.csv" "copies" "archive"')
    text += tool(r'@EXEDIR@\SPFDelete.bat "renamed.csv" "N"') + tool("{END-IF}")
    project = build(tmp_path, text)
    review(project)
    assert "if not source_df.empty:" in (project / "main.py").read_text()
    assert "def copy_files(" in (project / "ops.py").read_text()
    assert not (project / "legacy_win.py").exists()
    app = offline.load(project)
    assert app.handle()[0]
    work = next((project / "KM/output").iterdir())
    assert (work / "archive/renamed.csv").read_text().splitlines() == ["x", "a;b"]
    assert not (work / "renamed.csv").exists()
    with ZipFile(work / "result.zip") as archive:
        assert archive.read("source.csv").splitlines() == [b"x", b"a;b"]


def test_wait_and_archives(tmp_path, offline):
    text = block("/WRITE-FILE=Y\n/CSV=note.txt", "abc")
    text += tool('WAITFILE "note.txt" "1"') + tool('WAIT-FILE "note.txt" "1"')
    text += tool('ZIP "*.txt" "notes.zip"') + tool('SPFUNZIP "notes.zip" "unpacked"')
    project = build(tmp_path, text)
    review(project)
    source = (project / "ops.py").read_text()
    assert source.count("def wait_file(") == 1
    # File-only operations must load with just the standard library.
    subprocess.run([sys.executable, "-I", "-S", project / "ops.py"], check=True)
    assert all(dep not in source for dep in ("datasyncx", "jinja2", "shutil"))
    assert offline.load(project).handle()[0]
    work = next((project / "KM/output").iterdir())
    assert (work / "unpacked/note.txt").read_text() == "abc"
    with pytest.raises(TimeoutError):
        files.Wait.wait_file(work / "missing", 0)


def test_reports_and_attachments(tmp_path, offline):
    text = block("/ENGINE=SQLite\n/CSV=ops.csv", "SELECT 'a & b' AS label")
    text += block("/REPORT=HTML-LAYOUT", ":FILE:out.html\n:TITLE:A & B\n<p>Intro</p>")
    text += tool('EMAIL "ops.csv" "" "One" "out.html"')
    text += tool('OUTLOOK "ops.csv,out.html" "" "Two" "Body"')
    project = build(tmp_path, text)
    review(project)
    assert "Jinja2" in (project / "requirements.txt").read_text()
    assert offline.load(project).handle()[0]
    first, second = offline.mail.call_args_list
    assert "A &amp; B" in first.kwargs["mail_content"]
    assert "a &amp; b" in first.kwargs["mail_content"]
    csv_path = Path(first.kwargs["file"])
    report = csv_path.with_name("out.html")
    assert csv_path.read_text().splitlines() == ["label", "a & b"]
    assert report.read_text() == first.kwargs["mail_content"]
    with ZipFile(second.kwargs["file"]) as archive:
        assert archive.namelist() == ["ops.csv", "out.html"]
        assert archive.read("out.html") == report.read_bytes()
        assert archive.read("ops.csv") == csv_path.read_bytes()


def test_plain_templates_and_append(tmp_path, offline, monkeypatch):
    from vg2c.templates import query_init

    monkeypatch.setenv("password", "offline-test")
    monkeypatch.setenv("offline", "before")
    assert query_init.creds()["username"] == "offline"
    assert os.environ["offline"] == "offline-test"
    path = tmp_path / "rows.csv"
    rows = pd.DataFrame({"id": ["01", "02"]})
    files.Append.smart_append(path, rows, pd.DataFrame({"id": ["02", "03"]}))
    assert path.read_text().splitlines() == ["id", "01", "02", "03"]


def test_real_workflow_offline(tmp_path, offline):
    project = convert_file(ROOT / "CSR_IAM_v2.txt", tmp_path / "app")
    review(project)
    app = offline.load(project)
    mars, aries = offline.data.MarsReader.return_value, offline.data.AriesReader.return_value
    mars.read.return_value = pd.DataFrame()
    aries.read.return_value = pd.DataFrame()
    assert app.handle() == (True, "Workflow completed", "candidates=0")
    aries.read.assert_not_called()
    offline.logger.info.assert_any_call("Step 02 [aries_data]: completed (0 rows)")
    site = tmp_path / app.script_name / "KM"
    config = site / "CONFIG/config.txt"
    config.write_text("Parameter,Value\ndCSR,Y\ndMWF,Y\ndATTB,N\ndCCB,X\ndHNote,T\ndHCat,A\n")
    (site / "CONFIG/email_list.txt").write_text("test@example.invalid")
    mars.read.return_value = pd.DataFrame(
        [dict(LOT_1="001", OPERATION_1="2303", NEWQTY1=5, PATCH_SLI="X", INTERPOSER_SLI="Y")]
    )
    assert app.handle() == (True, "Workflow completed", "candidates=0")
    offline.mail.assert_not_called()
    row = dict(
        facility="A15",
        operation="2303",
        module_name="IAM",
        tool_entity="X",
        primary_entity="T",
        processing_start_date="",
        processing_end_date="",
        lot="001",
        product="p",
        prodgroup3="g",
        product_desc="x",
        owner="o",
        visual_id="00",
        ws_loss_code=None,
        media_in_x=1,
        media_in_y=2,
    )
    aries.read.return_value = pd.DataFrame(
        [
            dict(row, parameter=k, numeric_value=v)
            for k, v in [("PATCH_LIFT_ROI4", 2000), ("PATCH_LIFT_ROI_MAX", 2030)]
        ]
    )
    assert app.handle() == (True, "Workflow completed", "candidates=1")
    assert ":schema.F_LotHist" in mars.read.call_args.kwargs["query"]
    assert "('001')" in aries.read.call_args.kwargs["query"]
    assert offline.mail.call_args.kwargs["receiver"] == ["test@example.invalid"]
    content = offline.mail.call_args.kwargs["mail_content"]
    assert "001" in content and "Lot on hold due to suspected MLI NCO" in content
    assert "Configurations applied" in content and "dATTB: N" in content
    assert "patch_lift_roi1" in content and "VIDCount" not in content and "newqty1" not in content
    assert (site / "HIST/HIST.txt").read_text().splitlines() == ["Lot_NCORisk", "001"]
    offline.client.assert_not_called()
    assert not (tmp_path / "csr").exists()
    [mms] = (tmp_path / "mms").glob("*_offline_output.pickle.csv")
    rows = pd.read_csv(mms, dtype=str, keep_default_na=False)
    assert rows.shape == (1, 21)
    assert (
        list(rows.columns)
        == (
            "DATE EMAIL MODULE SIGNALTYPE COMPONENT_ID HOLD_LOT AUTO_CONTAIN SHOULD_EMAIL MMS "
            "ALARMTYPE SUB_ENTITY_1 SUB_ENTITY_2 SUB_ENTITY_3 FACILITY PRODGROUP3 ENTITY "
            "DEFECT_SIDE DEFECT_MODE LOT_OWNR IMPACT_LOT_VI IMPACT_VIDS"
        ).split()
    )
    assert rows.loc[
        0, ["IMPACT_LOT_VI", "PRODGROUP3", "ENTITY", "ALARMTYPE", "EMAIL"]
    ].tolist() == ["001", "g", "T", "IAM_CWF_NCO", "test@example.invalid"]
    assert (
        app.handle() == (True, "Workflow completed", "candidates=0")
        and offline.mail.call_count == 1
    )
    messages = "\n".join(call.args[0] for call in offline.logger.info.call_args_list)
    for msg in (
        "MARS returned",
        "ARIES returned",
        "Step 05 [lot_for_csr]: completed (1 rows)",
        "AED action disabled",
        "HIST.txt: appended 1",
        str(mms),
        "candidates=1",
    ):
        assert msg in messages
    mars.read.side_effect = RuntimeError("offline")
    with pytest.raises(RuntimeError, match="offline"):
        app.handle()
    with (site / "VF_CE.txt").open() as stream:
        log = list(csv.reader(stream))
    assert len(log) == 5 and log[-1][2:] == ["KM", "Y", "Y", "N"] and "+08:00" in log[-1][0]
    assert not list(site.rglob("*.tab"))
    query = sys.modules["query"]
    values = query.sql_in_list(pd.Series(["a'b", *range(1000)]), "id IN")
    assert values.count("OR id IN") == 1 and "'a''b'" in values
    assert query.sql_in_list(pd.Series([], dtype=str), "id IN") == "(NULL)"


def test_aed_gating_and_positional_test_calls(tmp_path, offline, monkeypatch):
    app = offline.load(convert_file(ROOT / "CSR_IAM_v2.txt", tmp_path / "app"))
    ops = app.ops
    lots = pd.DataFrame({"Lot_NCORisk": ["001", "001"]})
    raw = pd.DataFrame(
        {
            "lot_1": ["001", "002"],
            "lot": ["001", "002"],
            "operation": ["2303", "2304"],
            "patch_lift_roi4": [2000, 2010],
            "patch_lift_roi_max": [2030, 2040],
        }
    )
    ipm = app.query_ipm_data(raw)
    cfg = {"dATTB": "Y", "dCSR": "N", "dCCB": "ref"}
    ops.process_csr("KM", lots, ipm, cfg)
    ops.process_mms("KM", ipm, [], cfg)
    assert not (tmp_path / "mms").exists()
    offline.client.assert_not_called()
    cfg["dCSR"] = "Y"
    offline.client.return_value.lot_contain.return_value = {"status": "OK"}
    ops.process_csr("KM", lots, ipm, cfg)
    offline.client.assert_called_once_with(facility="A15")
    offline.client.return_value.lot_contain.assert_called_once_with("001", "2303", "ref")
    offline.logger.info.assert_any_call("AED lot_contain lot=001, status=OK")
    monkeypatch.setenv("ENV_MODE", "test")
    ops.process_csr("KM", lots, ipm, cfg)
    offline.helper.assert_called_once_with(facility="KM")
    remote = offline.helper.return_value.import_remote_method
    remote.assert_called_once_with("utils.aed_api", "AEDAPIClient", "lot_contain")
    remote.return_value.assert_called_once_with("001", "2303", "ref")
    ops.load_site_var("TZONE")
    offline.helper.return_value.import_remote_variable.assert_called_once_with("config", "TZONE")


def test_sparse_pivot_and_sqlite_backfill():
    from vg2c.templates.query_init import pivot, run_sqlite

    raw = pd.DataFrame(
        {
            "LOT": ["001", "001", "002", "003", "003"],
            "EXTRA": [None] * 5,
            "HEADER": ["A", "B", "B", "A", "B"],
            "VALUE": [900, 2040, 2040, 2000, 2030],
        }
    )
    wide = pivot(raw, "header", "value", "max")
    result = run_sqlite(
        "SELECT lot, [extra], [missing] FROM screened WHERE [b] >= :limit",
        setup="CREATE TABLE screened AS SELECT s.*, s.[missing] FROM [data] s WHERE s.[a]>=2000;",
        params={"limit": 2030},
        data=wide,
    )
    assert result.to_dict("records") == [{"lot": "003", "extra": "", "missing": None}]
    assert "missing" not in wide and "HEADER" in raw
    assert run_sqlite("SELECT [absent] AS [absent] FROM t", t=wide)["absent"].isna().all()


def test_hold_only_csr(tmp_path, offline):
    text = block("/ENGINE=SQLite\n/CSV=lots.csv", "SELECT '0007' AS lot, '1234' AS operation")
    text += block(
        "/ENGINE=SQLite\n/TABLE=lots.csv:T0\n/CSV=RESULT_hold.csv",
        "SELECT DISTINCT [lot] AS [HOLD_LOT], 'N' AS [AUTO_CONTAIN], "
        "'<<<dHCat>>>' AS [HOLDCATEGORY], '<<<dHNote>>>' AS [HOLD_NOTE] FROM [T0]",
    )
    app = offline.load(build(tmp_path, text))
    config = tmp_path / app.script_name / "KM/CONFIG/config.txt"
    config.parent.mkdir(parents=True)
    config.write_text("Parameter,Value\ndCSR,Y\ndATTB,Y\ndHCat,ABC\ndHNote,Check lot\n")
    assert app.handle()[0]
    offline.client.return_value.lot_hold.assert_called_once_with("0007", "1234", "ABC", "Check lot")
    offline.mail.assert_not_called()


def test_history_atomic_replace(tmp_path, offline, monkeypatch):
    ops = offline.load(convert_file(ROOT / "CSR_IAM_v2.txt", tmp_path / "app")).ops
    path = tmp_path / "HIST.txt"
    assert ops.read_history(path).empty
    path.write_text("\n")
    assert ops.read_history(path).empty
    path.write_text("LOT\n001\n001\n")
    history = ops.read_history(path)
    new = pd.DataFrame({"candidate": ["001", "002"]})
    with monkeypatch.context() as patch:
        patch.setattr(ops.os, "replace", Mock(side_effect=OSError("offline failure")))
        with pytest.raises(OSError, match="offline failure"):
            ops.update_history(path, history, new)
        assert path.read_text() == "LOT\n001\n001\n"
    assert ops.update_history(path, history, new)["LOT"].tolist() == ["001", "002"]
    assert path.read_text().splitlines() == ["LOT", "001", "002"]


def test_python_and_copy_destination(tmp_path, offline, monkeypatch):
    body = r"""from pathlib import Path
name = Path("a").name.split("\\")[-1]
"""
    text = block("/WRITE-FILE=Y\n/CSV=helper.py", body)
    text += tool(r'@EXEDIR@\Run_Python_Script.va "helper.py" "--local"')
    text += block("/WRITE-FILE=Y\n/CSV=one.csv", "id\n001")
    text += tool(r'@EXEDIR@\SPFCopy.bat "one.csv" "two.csv" "N"')
    text += block("/UTILITIES={PYSCRIPT}", "assert (work / 'two.csv').is_file()")
    project = build(tmp_path, text)
    review(project)
    assert "COPY templates/" in (project / "dockerfile").read_text()
    assert (project / "ops.py").read_text().count("def copy_files(") == 1
    assert "ops.copy_files(" in (project / "main.py").read_text()
    app = offline.load(project)
    run = Mock()
    monkeypatch.setattr(app.subprocess, "run", run)
    assert app.handle()[0]
    script = Path(run.call_args.args[0][1])
    assert ast.dump(ast.parse(script.read_text())) == ast.dump(ast.parse(body))
    assert run.call_args.kwargs["check"]
    assert (script.parent / "two.csv").read_text().splitlines() == ["id", "001"]


def test_determinism_and_aliases(tmp_path):
    text = block("/NODE=KM.OASYS\n/CSV=Rows.csv", "select * from @OASYSSCHEMA@T")
    text += block(
        "/ENGINE=SQLite\n/TABLE=Rows.csv:T0\n/CSV=Final.csv",
        "select ROW_NUMBER() over (order by lot) as seq from T0",
    )
    first = build(tmp_path, text)
    second = convert_file(tmp_path / "My task.txt", tmp_path / "other")
    for path in first.rglob("*"):
        if path.is_file():
            assert path.read_bytes() == (second / path.relative_to(first)).read_bytes()
    code = (first / "query/q01_rows.py").read_text()
    assert "OracleReader" in code and 'load_site_var("OASYS")[site]' in code
    assert "run_sqlite(SQL, t0=rows)" in (first / "query/q02_final.py").read_text()
    assert "Jinja2" not in (first / "requirements.txt").read_text()


@pytest.mark.parametrize(
    "source",
    [ROOT / "CSR_IAM_v2.txt", GOLD, Path(os.getenv("VG2C_ICMPCS_TXT", ROOT / "ICMPCS.txt"))],
)
def test_exports(tmp_path, source):
    if not source.exists():
        pytest.skip(f"External input missing: {source.name}")
    project = convert_file(source, tmp_path / "out")
    review(project)
    files = list(project.rglob("*.py"))
    code = "\n".join(p.read_text(encoding="utf-8") for p in files)
    assert "pivot_table(" in code and "pd.merge(" in code
    assert "SQL_Get_CSV_List" not in code and ".tab" not in code
    assert "executescript(" in code and ".isin(hist_lots)" in code
    # Budget one purpose line per definition. Longer documentation still counts.
    definitions = [
        node
        for path in files
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, (ast.ClassDef, ast.FunctionDef))
    ]
    assert all(ast.get_docstring(node) for node in definitions)
    lines = code.replace("from __future__ import annotations\n\n", "").splitlines()
    assert len(lines) - len(definitions) < 750
    assert not (project / "legacy_win.py").exists()
    if source in (ROOT / "CSR_IAM_v2.txt", GOLD):
        query = project / "query"
        assert {p.name for p in query.glob("*.py")} == {
            "__init__.py",
            "q01_mars_data.py",
            "q02_aries_data.py",
            "q03_parmi_ipm_raw.py",
            "q04_ipm_data.py",
            "q05_lot_for_csr.py",
        }
        raw = (query / "q01_mars_data.py").read_text() + (query / "q02_aries_data.py").read_text()
        assert "Replace(Replace" not in raw and "SELECT * FROM (" in raw
        assert "Interposer_SLI Is Not Null" in raw and "Max(bams3.numeric_value)" in raw
        assert "GROUP BY" in raw and "To_Char(bams0.processing_start_time" in raw
        screen = (query / "q04_ipm_data.py").read_text()
        assert screen.count("[lot_1]") == 1 and "a0.*" in screen
        assert "CSRPATH" not in code and "SPFMMSTMP" not in code


@pytest.mark.skipif(
    os.getenv("VG2C_NATIVE_TESTS") != "1", reason="Opt in to installed export-only CLI"
)
@pytest.mark.parametrize(
    "source", [GOLD.with_suffix(".VG2"), *SAMPLES.glob("*.vg2")], ids=lambda p: p.stem[:35]
)
def test_native_corpus(tmp_path, source):
    project = convert_file(source, tmp_path / "out")
    review(project)
    if source.stem == GOLD.stem:
        text = convert_file(GOLD, tmp_path / "text")
        for path in project.rglob("*.py"):
            assert path.read_bytes() == (text / path.relative_to(project)).read_bytes()


def test_csr_workflow_order():
    tasks, names = load(ROOT / "CSR_IAM_v2.txt")
    steps = normalize(tasks, names)
    *extracts, raw, signal, mms = steps
    assert [step.name for step in extracts] == ["mars_data", "aries_data", "parmi_ipm_raw"]
    assert all(isinstance(step, Conditional) for step in (raw, signal, mms))
    assert [step.test.row_file.lower() for step in (raw, signal, mms)] == [
        "parmi_ipm_raw.csv",
        "data.csv",
        "data.csv",
    ]
    assert [stage.name for stage in raw.body] == ["ipm_data", "lot_for_csr"]
    gate, report, update = signal.body
    assert isinstance(gate, Conditional)
    assert (gate.test.left, gate.test.operator, gate.test.right) == ("VAR(<<<DCSR>>>)", "==", "Y")
    assert [op.kind for op in gate.body] == ["CSR"]
    assert (report.kind, update.kind) == ("CSR-REPORT", "SMARTAPPEND")
    [submission] = mms.body
    assert isinstance(submission, Conditional)
    assert (submission.test.left, submission.test.operator, submission.test.right) == (
        "VAR(<<<DMWF>>>)",
        "==",
        "Y",
    )
    assert [op.kind for op in submission.body] == ["MMS"]


def test_three_embedded_queries(tmp_path, monkeypatch, offline):
    source = tmp_path / "Chain.vg2"
    names = ["FetchLots", "FilterLots", "CountLots"]
    outputs = ["temp1.tab", "temp2.tab", "final.csv"]
    source.write_text(
        "\n".join(f"U->Pre/Post Query:Y{{{n}}}" for n in names)
        + "\n"
        + "\n".join(f'/EMBED=VG2;{n}\n"EXCEL:","{out}"' for n, out in zip(names, outputs))
    )
    text = block("/ENGINE=SQLite\n/CSV=temp1.tab", "SELECT 1 AS lot")
    text += block(
        "/ENGINE=SQLite\n/TABLE=temp1.tab:t\n/CSV=temp2.tab", "SELECT lot FROM t WHERE lot=1"
    )
    text += block(
        "/ENGINE=SQLite\n/TABLE=temp2.tab:t\n/CSV=final.csv", "SELECT count(*) AS n FROM t"
    )
    monkeypatch.setattr("vg2c.source.transcribe", lambda path: text.encode())
    project = convert_file(source)
    review(project)
    assert sorted(p.stem for p in (project / "query").glob("q*.py")) == [
        "q01_fetch_lots",
        "q02_filter_lots",
        "q03_count_lots",
    ]
    app = offline.load(project)
    count = Mock(wraps=app.query_count_lots)
    monkeypatch.setattr(app, "query_count_lots", count)
    assert app.handle()[0]
    assert count.call_args.args[0]["lot"].tolist() == [1]


def test_query_prefix_and_collisions(tmp_path):
    text = "".join(
        block(f"/ENGINE=SQLite\n/CSV={name}.csv", "SELECT 1")
        for name in ("Query_Lots", "Lots", "Query_1")
    )
    project = build(tmp_path, text)
    review(project)
    main = (project / "main.py").read_text()
    assert "query_query_" not in main
    assert "query_lots()" in main and "query_lots_2()" in main
    assert "query_step_1()" in main


@pytest.mark.parametrize(
    "markers",
    [
        ["{ELSE}"],
        ["{END-IF}"],
        ["{START-MACRO} rows.csv", "{END-IF}"],
        ["{IF-THEN} x EQ Y", "{ELSE}", "{ELSE}", "{END-IF}"],
        ["{IF-THEN} x EQ Y", "{END-MACRO}"],
        ["{START-MACRO} rows.csv"],
    ],
)
def test_mismatched_blocks_are_rejected(tmp_path, markers):
    with pytest.raises(ValueError, match="Unmatched|Missing"):
        build(tmp_path, "".join(map(tool, markers)))
    assert not (tmp_path / "NGICMPCS_MY_TASK").exists()


def test_preserve_nested_loop_and_else(tmp_path, offline):
    text = block("/ENGINE=SQLite\n/CSV=rows.csv", "SELECT 'a' AS flag UNION ALL SELECT 'b'")
    text += tool("{START-MACRO} rows.csv")
    text += tool("{IF-THEN} flag EQ a")
    text += block("/WRITE-FILE=Y\n/CSV=first.txt", "first")
    text += tool("{ELSE}") + block("/WRITE-FILE=Y\n/CSV=second.txt", "second")
    text += tool("{END-IF}") + tool("{END-MACRO}")
    text += block("/WRITE-FILE=Y\n/CSV=after.txt", "after")
    project = build(tmp_path, text)
    assert offline.load(project).handle()[0]
    work = next((project / "KM/output").iterdir())
    assert {p.name for p in work.iterdir()} == {"first.txt", "second.txt", "after.txt"}


def test_skipped_query_does_not_skip_later_operations(tmp_path, offline):
    text = block("/ENGINE=SQLite\n/CSV=empty.csv", "SELECT 1 AS lot WHERE 0")
    text += tool("{ROWS-IN-FILE} empty.csv n") + tool("{IF-THEN} n GT 0")
    text += block("/ENGINE=SQLite\n/CSV=lots.csv", "SELECT 1 AS lot")
    text += tool("{END-IF}") + tool("{ROWS-IN-FILE} lots.csv m")
    text += tool("{IF-THEN} m GT 0") + block("/WRITE-FILE=Y\n/CSV=unexpected.txt", "wrong")
    text += tool("{END-IF}") + block("/WRITE-FILE=Y\n/CSV=after.txt", "after")
    text += tool("{IF-THEN} m GT 0") + block("/WRITE-FILE=Y\n/CSV=terminal.txt", "wrong")
    text += tool("{END-IF}")
    project = build(tmp_path, text)
    main = (project / "main.py").read_text()
    assert main.count("if not lots_df.empty:") == 2
    assert offline.load(project).handle()[0]
    work = next((project / "KM/output").iterdir())
    assert [p.name for p in work.iterdir()] == ["after.txt"]


@pytest.mark.parametrize(("site", "expected"), [("KM", "yes"), ("AZ", "no")])
def test_branch_output_is_shared_by_filename(tmp_path, offline, monkeypatch, site, expected):
    monkeypatch.setenv("SITE", site)
    text = tool("{IF-THEN} VAR(<<<CL_SITE>>>) EQS KM")
    text += block("/ENGINE=SQLite\n/CSV=choice.csv", "SELECT 'yes' AS selected")
    text += tool("{ELSE}")
    text += block("/ENGINE=SQLite\n/CSV=choice.csv", "SELECT 'no' AS selected")
    text += tool("{END-IF}") + tool("ZIP choice.csv result.zip")
    project = build(tmp_path, text)
    app = offline.load(project)
    monkeypatch.setattr(app, "get_site_tz", lambda site: None)
    assert app.handle()[0]
    work = next((project / site / "output").iterdir())
    with ZipFile(work / "result.zip") as archive:
        assert archive.read("choice.csv").decode().splitlines() == ["selected", expected]


def test_csr_report_runs_with_switches_off(tmp_path, offline, monkeypatch):
    project = convert_file(ROOT / "CSR_IAM_v2.txt", tmp_path / "app")
    app = offline.load(project)
    data = pd.DataFrame({"lot": ["001"]})
    for name in ["mars_data", "aries_data", "parmi_ipm_raw", "ipm_data", "lot_for_csr"]:
        monkeypatch.setattr(app, "query_" + name, Mock(return_value=data))
    calls = Mock()
    for name in ["process_csr", "send_csr_report", "update_history", "process_mms"]:
        monkeypatch.setattr(app.ops, name, getattr(calls, name))
    assert app.handle()[0]
    assert [call[0] for call in calls.mock_calls] == ["send_csr_report", "update_history"]


def test_automatic_registration_and_snapshot():
    registry = Registry()

    class Abstract(Translator, registry=registry):
        kinds = ("ABSTRACT",)

    assert not registry.handlers
    before = registry.snapshot()

    class Utility(Abstract, registry=registry):
        kinds = ("FIRST", "SECOND")

        def emit(self, task, ctx):
            ctx.add("run()")

    class Helper(Utility, registry=registry):
        pass

    assert registry.handlers == {"FIRST": Utility, "SECOND": Utility}
    assert not before.handlers
    assert "FIRST" not in DEFAULT.handlers


@pytest.mark.parametrize("aliases", [("NEW", "COPY"), ("NEW", "NEW")])
def test_registration_rejects_duplicates_atomically(aliases):
    registry = DEFAULT.snapshot()
    with pytest.raises(ValueError, match="Duplicate emitter"):

        class Conflict(files.Copy, registry=registry):
            kinds = aliases

    assert "NEW" not in registry.handlers
    assert registry.handlers["COPY"] is files.Copy


def test_copy_aliases_share_one_runtime_declaration(tmp_path, offline):
    import inspect

    text = block("/WRITE-FILE=Y\n/CSV=input.txt", "payload")
    text += tool('COPY "input.txt" "renamed.txt"')
    text += tool('SPFCOPY "input.txt" "staging"')
    text += tool('ROBOCOPY "*.txt" "staging" "archive" "/MOV"')
    project = build(tmp_path, text)
    review(project)
    main = (project / "main.py").read_text()
    assert main.count("ops.copy_files(") == 3
    assert "shutil.copy2" not in main
    code = (project / "ops.py").read_text()
    assert code.count("def copy_files(") == 1
    assert "def deliver(" not in code
    assert "Copy" not in code and "@staticmethod" not in code
    app = offline.load(project)
    assert not hasattr(files.Copy, "function")
    assert inspect.signature(app.ops.copy_files) == inspect.signature(files.Copy.copy_files)
    assert app.handle()[0]
    work = next((tmp_path / app.script_name / "KM/output").iterdir())
    assert (work / "renamed.txt").read_text() == "payload"
    assert (work / "archive/input.txt").read_text() == "payload"
    assert not (work / "staging/input.txt").exists()


def test_operation_registration_checks_calls_and_name_collisions():
    from vg2c.context import WorkflowContext

    class Other:
        @staticmethod
        def copy_files(destination):
            pass

    ctx = WorkflowContext(DEFAULT)
    with pytest.raises(TypeError, match="destination"):
        ctx.call(files.Copy.copy_files)
    assert not ctx.plan.operations
    ctx.call(files.Copy.copy_files, "work", "source")
    with pytest.raises(ValueError, match="Conflicting runtime functions named copy_files"):
        ctx.call(Other.copy_files, "work")


def test_conditional_uses_row_counts_on_both_sides(tmp_path, offline):
    text = block("/ENGINE=SQLite\n/CSV=first.csv", "SELECT 1 AS n")
    text += block("/ENGINE=SQLite\n/CSV=second.csv", "SELECT 1 AS n WHERE 0")
    text += tool("{ROWS-IN-FILE} first.csv a") + tool("{ROWS-IN-FILE} second.csv b")
    text += tool("{IF-THEN} a GT 0 AND b GT 0")
    text += block("/WRITE-FILE=Y\n/CSV=unexpected.txt", "wrong")
    text += tool("{ELSE}") + block("/WRITE-FILE=Y\n/CSV=expected.txt", "ok")
    text += tool("{END-IF}")
    project = build(tmp_path, text)
    assert "if not first_df.empty and not second_df.empty:" in (project / "main.py").read_text()
    assert offline.load(project).handle()[0]
    work = next((project / "KM/output").iterdir())
    assert [p.name for p in work.iterdir()] == ["expected.txt"]


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8-sig", "cp1252"])
def test_text_and_native_exports_share_decoding(tmp_path, monkeypatch, encoding):
    raw = block("/ENGINE=SQLite\n/CSV=data.csv", "SELECT 'café'").encode(encoding)
    txt = tmp_path / "sample.txt"
    txt.write_bytes(raw)
    vg2 = txt.with_suffix(".vg2")
    vg2.write_bytes("native document".encode("utf-16"))
    monkeypatch.setattr("vg2c.source.transcribe", lambda path: raw)
    assert load(txt) == load(vg2) == (parse(raw.decode(encoding)), {})


def test_structured_steps_use_the_supplied_registry():
    from vg2c.planner import plan_workflow
    from vg2c.workflow.model import Loop

    registry = Registry()

    class RecordBlock(Translator, registry=registry):
        kinds = (Conditional, Loop)

        def emit(self, task, ctx):
            ctx.add(f"visit({type(task).__name__!r})")

    text = tool("{IF-THEN} FLAG EQ Y") + tool("{END-IF}")
    text += tool("{START-MACRO} input.csv") + tool("{END-MACRO}")
    steps = normalize(parse(text), {})
    plan = plan_workflow(steps, registry)
    assert plan.workflow.splitlines() == ["visit('Conditional')", "visit('Loop')"]


def test_frame_visibility_and_reassignment():
    from vg2c.context import FrameStore
    from vg2c.plan import ProjectPlan

    frames = FrameStore()
    plan = ProjectPlan()
    frames.register("Lots.csv", "lots_df", None, (1,), None)
    assert frames.resolve("LOTS.csv", (1, 2), plan) == "lots_df"
    assert not plan.defaults
    assert frames.resolve("lots.csv", (3,), plan) == "lots_df"
    assert frames.register("lots.csv", "other_df", None, (3,), None) == "lots_df"
    assert frames.resolve("Lots.csv", (), plan) == "lots_df"
    assert plan.defaults == ["lots_df"]
    assert len(frames) == 1


def test_actual_script_history_filter(tmp_path, offline, monkeypatch):
    project = convert_file(ROOT / "tests/fixtures/actual_script.txt", tmp_path / "app")
    review(project)
    app = offline.load(project)
    lookup = tmp_path / "MAOATM/Config/VF_POR_Cfg/ICM_PCS/ICMPCS_SUBPLANE_CSR_DLA"
    lookup.mkdir(parents=True)
    monkeypatch.setenv("MOUNT_AZATSHFS_INTEL_COM_AZATANALYSIS", str(tmp_path))
    (lookup / "Product_Lookup.csv").write_text("site,prodgroup3\nKM,Example\n")
    mars = offline.data.MarsReader.return_value
    mars.read.return_value = pd.DataFrame()
    assert app.handle() == (True, "Workflow completed", "")
    assert "('Example')" in mars.read.call_args.kwargs["query"]
    source = pd.DataFrame({"lot": ["001", "002"], "operation": ["A", "B"]})
    first = app.query_intermediate_11(source, pd.DataFrame())
    assert first["lot"].tolist() == ["001", "002"]
    later = app.query_intermediate_11(source, pd.DataFrame({"lot": ["001"]}))
    assert later[["lot", "DLA_operation"]].values.tolist() == [["002", "B"]]


def test_new_icmpcs_history_list(tmp_path, offline):
    project = convert_file(ROOT / "tests/fixtures/new_icmpcs.txt", tmp_path / "app")
    review(project)
    app = offline.load(project)
    mars = offline.data.MarsReader.return_value
    mars.read.return_value = pd.DataFrame({"LOT": ["002"]})
    assert app.query_mars_data(pd.DataFrame(), "KM")["lot"].tolist() == ["002"]
    assert "SELECT NULL FROM dual WHERE 1=0" in mars.read.call_args.kwargs["query"]
    app.query_mars_data(pd.DataFrame({"lot": ["001"]}), "KM")
    assert "('001')" in mars.read.call_args.kwargs["query"]
    source = (project / "main.py").read_text()
    assert not (project / "legacy_win.py").exists()
    assert "range(0, len(bin4_df), 5000)" in source
    assert "pd.concat(" in source and "pd.read_csv(" not in source


def test_history_filter_preserves_different_projection(tmp_path, offline):
    source = block(
        "/ENGINE=SQLite\n/TABLE=screen.csv\n/CSV=names.csv",
        "SELECT a.[name] FROM [screen] a WHERE NOT (a.[lot] IN "
        'SQL_Get_CSV_List("HIST.csv", "1", "a.[lot] In"))',
    )
    app = offline.load(build(tmp_path, source))
    screen = pd.DataFrame({"lot": ["001", "002"], "name": ["first", "second"]})
    result = app.query_names(screen, pd.DataFrame({"lot": ["001"]}))
    assert result.to_dict("records") == [{"name": "second"}]


@pytest.mark.parametrize(
    "source", sorted((ROOT / "tests/fixtures").rglob("*.txt")), ids=lambda p: p.stem
)
def test_fixture_projects(tmp_path, offline, monkeypatch, source):
    """Import every export with isolated services and exercise real SQL and local outputs."""
    from vg2c.workflow.patterns import business_tasks

    project = convert_file(source, tmp_path / "project")
    if source.stem.startswith("reflow"):
        # The exported image paths are SQL data, including intentional UNC separators.
        sql_module = next((project / "query").glob("q02_*.py"))
        sql = next(
            n.value.value
            for n in ast.parse(sql_module.read_text()).body
            if isinstance(n, ast.Assign) and n.targets[0].id == "SQL"
        )
        assert r"'\\' || nxr0.image_filer_address || '\'" in sql
        assert "query/" in (project / "dockerfile").read_text()
        assert "finally:" in (project / "main.py").read_text()
    else:
        review(project)
    app = offline.load(project)
    site = tmp_path / app.script_name / "KM"
    tasks = list(business_tasks(load(source)[0]))
    queries = [t for t in tasks if t.kind == "QUERY"]
    assert len(list((project / "query").glob("q*.py"))) == len(queries)
    name = source.stem
    mount = tmp_path / "mount"
    for prefix in ("KMAT", "PGAT", "VNAT", "AZAT"):
        monkeypatch.setenv(f"MOUNT_{prefix}SHFS_INTEL_COM_{prefix}ANALYSIS", str(mount))
    monkeypatch.setattr(sys.modules["config"], "OASYS", {"KM": "TEST_OWNER"}, raising=False)
    tcb = mount / "MAOATM/KuAT/TCB"
    tcb.mkdir(parents=True)
    (tcb / "Yield Loss.csv").write_text("prod,lot\nA,001\n")
    readers = [offline.data.MarsReader, offline.data.AriesReader, offline.data.OracleReader]
    for reader in readers:
        reader.return_value.read.return_value = pd.DataFrame()
    if name in ("html_test", "TimeDelta", "hamizah"):
        assert not (project / "legacy_win.py").exists()
        assert "JMP and JSL steps are ignored" in (project / "README.md").read_text()
    if name == "html_test":
        with pytest.raises(FileNotFoundError):
            app.handle()
        offline.mail.assert_not_called()
        (tcb / "atrms_percentage.csv").write_text("total_pcg,total_flag,ce%\n10,2,80%\n")
        (tcb / "atrms_summary.csv").write_text("operation,pcg\n1204,Example\n")
        (tcb / "atrms_raw.csv").write_text("raw\nexample\n")
        assert app.handle()[0]
        mail = offline.mail.call_args.kwargs
        assert "80%" in mail["mail_content"] and "Example" in mail["mail_content"]
        assert Path(mail["file"]) == tcb / "atrms_raw.csv"
        return
    if name == "TimeDelta":
        (tcb / "TimeDelta.csv").write_text("lot,timedelta_max\n")
    if name == "script_short":
        with pytest.raises(FileNotFoundError):
            app.handle()
        (site / "input").mkdir()
        for values in ("", "001\n", "001\n001\n002\n"):
            (site / "input/ww_yield.csv").write_text("owner\n" + values)
            assert app.handle()[0]
            output = sorted(site.rglob("owner.csv"))[-1]
            assert output.read_text().splitlines() == ["owner", *dict.fromkeys(values.splitlines())]
        return
    if name in ("script_another", "vietnam_test_python"):
        dates = ["2025-01-01", "2025-01-07"] * 2
        data = pd.DataFrame([[1, 1, 1, *dates]], columns=queries[0].options["HEADERS"].split(","))
        offline.data.MarsReader.return_value.read.return_value = data
        if name == "vietnam_test_python":
            dash = mount / "MAOATM/VN/Applications/AE1Stop/EPOXY/Luc/Yield/Yield_DashBoard"
            (dash / "Data Dashboard").mkdir(parents=True)
            (dash / "QY.csv").write_text("report_name,eats_reports\nA,B\nA,B\n")
            (dash / "Data Dashboard/ww_yield.csv").write_text(
                "facility,prodgroup3,module,area,forum,owner\nKM,P,M,A,F,O\n"
            )

            def local_script(cmd, *, cwd, check):
                """Supply local substitutes for the workbook and dashboard scripts."""
                assert check
                if Path(cmd[1]).name == "yield_dashboard.py":
                    (cwd / "module_goal.csv").write_text("host_facility\nKM\n")
                elif Path(cmd[1]).name == "ref.py":
                    assert (cwd / "owner.csv").read_text().splitlines() == ["owner", "O"]
                    assert "Yes" in (cwd / "facility.csv").read_text()

            monkeypatch.setattr(app.subprocess, "run", local_script)
        assert app.handle()[0]
        if name == "script_another":
            assert "2025-01-01 12:00:00" in next(site.rglob("calendar_ref.csv")).read_text()
        else:
            assert len((dash / "QY.csv").read_text().splitlines()) == 2
        return
    if name == "actual_script":
        folder = mount / "MAOATM/Config/VF_POR_Cfg/ICM_PCS/ICMPCS_SUBPLANE_CSR_DLA"
        folder.mkdir(parents=True)
        (folder / "Product_Lookup.csv").write_text("site,prodgroup3\nKM,A\n")
        left = pd.DataFrame({"visual_id": ["v"], "carrier_x": ["2"], "carrier_y": ["3"]})
        right = pd.DataFrame({"visual_id_1": ["v"], "entity": ["E"], "bond_station": ["B"]})
        result = app.query_csr_server_ois_subplane(left, right)
        assert result["Entity_BS_X_Y"].tolist() == ["E_B_2_3"]
    assert app.handle()[0]
    assert not offline.client.called
    if name in ("new_icmpcs", "maxlidheight", "actual_script", "hamizah"):
        expected = ["Product_Lookup.csv"] if name == "actual_script" else []
        assert [p.name for p in site.rglob("*.csv")] == expected
    if name == "hamizah":
        # Two ordinary routes and one alternate route exercise both one-row loops.
        for node, reader in zip(("MARS", "ARIES"), readers[:2]):
            responses = []
            for branch in (queries[:15], queries[16:23], queries[16:23], queries[25:32]):
                for task in branch:
                    if task.node.upper() != node:
                        continue
                    row = {c: "L" for c in task.options["HEADERS"].split(",")}
                    if "CTHEADER" in task.options:
                        row[task.options["CTHEADER"]] = "measurement"
                    if task is queries[8]:
                        responses.append(
                            pd.DataFrame([dict(row, int_op=op) for op in ("2303", "2100", "2101")])
                        )
                    else:
                        responses.append(pd.DataFrame([row]))
            reader.return_value.read.side_effect = responses
        assert app.handle()[0]
        assert not list(site.rglob("MyInput.txt"))
        for filename, count in (("complete_data.csv", 2), ("complete_data_int.csv", 1)):
            result = pd.read_csv(next(site.rglob(filename)))
            assert result["tcb_lot"].tolist() == ["L"] * count
            assert "measurement" in result
    if name == "TimeDelta":
        assert next(site.rglob("timestamp_raw.csv")).is_file()
        offline.mail.assert_not_called()
        supplied = "lot,timedelta_max\nEXTERNAL,27\n"
        (tcb / "TimeDelta.csv").write_text(supplied)
        assert app.handle()[0]
        assert (tcb / "TimeDelta.csv").read_text() == supplied
        assert "EXTERNAL" in offline.mail.call_args.kwargs["mail_content"]
        offline.mail.assert_called_once()
    elif name == "tcb_yield":
        assert "001" in next(site.rglob("report.html")).read_text()
        assert len(next(site.rglob("Yield.tab")).read_text().splitlines()[0].split("\t")) == 8
    elif name not in ("hamizah", "new_icmpcs", "maxlidheight", "actual_script"):
        path = next(site.rglob(queries[-1].output))
        sep = "\t" if path.suffix == ".tab" else ","
        assert pd.read_csv(path, sep=sep).empty
        for count in (1, 2):
            for reader in readers:
                reader.return_value.read.reset_mock()
            for node, reader in zip(("MARS", "ARIES", "OASYS"), readers):
                frames = []
                for t in queries:
                    if t.node.upper() != node:
                        continue
                    labels = t.options["HEADERS"].split(",")
                    frame = pd.DataFrame({col: [str(i) for i in range(count)] for col in labels})
                    if "CTHEADER" in t.options:
                        frame[t.options["CTHEADER"]] = (
                            "metric_" + t.options["CTARRAY"].split(",")[0]
                        )
                    frames.append(frame)
                reader.return_value.read.side_effect = frames
            assert app.handle()[0]
            path = sorted(site.rglob(queries[-1].output))[-1]
            result = pd.read_csv(path, sep=sep)
            assert len(result) == count
            assert "NULL" not in result.columns
    first = next(t for t in queries if not t.sqlite)
    reader = readers[["MARS", "ARIES", "OASYS"].index(first.node.upper())]
    reader.return_value.read.side_effect = RuntimeError("offline failure")
    with pytest.raises(RuntimeError, match="offline failure"):
        app.handle()
    assert (site / "VF_CE.txt").is_file()


@pytest.mark.parametrize("stem", ["new_icmpcs", "maxlidheight"])
def test_batch_screening(tmp_path, offline, monkeypatch, stem):
    """Verify source-size boundaries, sparse pivots, statistics and error propagation."""
    project = convert_file(ROOT / f"tests/fixtures/{stem}.txt", tmp_path / "app")
    app = offline.load(project)
    mars = offline.data.MarsReader.return_value.read
    aries = offline.data.AriesReader.return_value.read
    lot = pd.DataFrame({"lot": ["L"]})
    moved = pd.DataFrame({"lot_1": ["L"], "operation": ["1266"], "transaction": ["MVIN"]})
    base = dict(lot="L", operation="2090", prodgroup3="P", test_end_date="2026", tester_id="T")
    bins = pd.DataFrame(
        [dict(base, visual_id=str(i), test_name="BINCODE", all_value="4") for i in range(8)]
    )
    heights = pd.DataFrame(
        [
            dict(base, visual_id=str(i), test_name=k, all_value=str(v))
            for i, v in enumerate([1] * 7 + [99])
            for k in ("MAXLIDHEIGHT", "MINLIDHEIGHT")
        ]
    )
    mars.side_effect = [lot, moved]
    aries.side_effect = [bins, heights]
    screen = Mock(wraps=app.query_maxlidheight_screen)
    flag = Mock(wraps=app.query_maxlidheight_flag)
    monkeypatch.setattr(app, "query_maxlidheight_screen", screen)
    monkeypatch.setattr(app, "query_maxlidheight_flag", flag)
    assert app.handle()[0]
    assert flag.call_args.args[0]["visual_id"].tolist() == ["7"]
    assert "('0', '1', '2', '3', '4', '5', '6', '7')" in aries.call_args.kwargs["query"]
    site = tmp_path / app.script_name / "KM"
    assert [p.name.lower() for p in site.rglob("*.csv")] == ["maxlidheight_flag.csv"]
    mars.side_effect = None
    mars.return_value = pd.DataFrame()
    fetch = Mock(side_effect=lambda chunk, site: pd.DataFrame({"id": [chunk.iloc[0, 0]]}))
    monkeypatch.setattr(app, "query_maxlidheight_temp", fetch)
    screen.side_effect = lambda *args: pd.DataFrame()
    flag.side_effect = lambda *args: pd.DataFrame()
    for count, sizes in [
        (0, []),
        (1, [1]),
        (5000, [5000]),
        (10000, [5000, 5000]),
        (10001, [5000, 5000, 1]),
    ]:
        fetch.reset_mock()
        screen.reset_mock()
        monkeypatch.setattr(
            app, "query_bin4", lambda *args, n=count: pd.DataFrame({"id": range(n)})
        )
        assert app.handle()[0]
        assert [len(call.args[0]) for call in fetch.call_args_list] == sizes
        if count:
            assert screen.call_args.args[1]["id"].tolist() == list(range(0, count, 5000))
        else:
            screen.assert_not_called()
    screen.reset_mock()
    fetch.side_effect = lambda *args: pd.DataFrame()
    assert app.handle()[0]
    screen.assert_not_called()
    fetch.side_effect = [pd.DataFrame({"id": [1]}), RuntimeError("batch failed")]
    with pytest.raises(RuntimeError, match="batch failed"):
        app.handle()
    screen.assert_not_called()


def test_append_and_batch_duplicates(tmp_path, offline):
    """Retain duplicate observations and handle a missing local append destination."""
    source = block("/ENGINE=SQLite\n/CSV=ids.csv", "SELECT '01' AS id UNION ALL SELECT '01'")
    source += tool("{RUN-LOOP} ids.csv slice.csv 1 N") + tool("{START-MACRO} slice.csv Y")
    source += block("/ENGINE=SQLite\n/TABLE=slice.csv\n/CSV=part.csv", "SELECT [id] FROM [slice]")
    source += tool("SMARTAPPEND all.csv part.csv") + tool("{END-MACRO}") + tool("{END-LOOP}")
    source += tool("SMARTAPPEND other.csv all.csv") + tool("SMARTAPPEND other.csv all.csv")
    app = offline.load(build(tmp_path, source))
    assert app.handle()[0]
    work = next((tmp_path / app.script_name / "KM/output").iterdir())
    assert (work / "all.csv").read_text().splitlines() == ["id", "01", "01"]
    assert (work / "other.csv").read_text().splitlines() == ["id"] + ["01"] * 4
    assert not (work / "slice.csv").exists()


@pytest.mark.parametrize(
    "markers",
    [
        ["{END-LOOP}"],
        ["{RUN-LOOP} in.csv out.csv 3"],
        ["{RUN-LOOP} in.csv out.csv 0", "{END-LOOP}"],
    ],
)
def test_invalid_batches(tmp_path, markers):
    """Reject malformed or non-progressing batch loops before publishing."""
    with pytest.raises(ValueError, match="LOOP"):
        build(tmp_path, "".join(map(tool, markers)))


def test_incremental_remote_lists(tmp_path, offline):
    """Chunk distinct non-null inputs and reuse each chunk in repeated predicates."""
    source = block("/ENGINE=SQLite\n/CSV=ids.csv", "SELECT 1 AS id")
    predicate = '(a.id In SQL_Get_CSV_List("ids.csv->2", id, "a.id In")'
    source += block(
        "/NODE=KM.ARIES\n/CSV=result.csv", f"SELECT * FROM t a WHERE {predicate} OR {predicate}"
    )
    app = offline.load(build(tmp_path, source))
    read = offline.data.AriesReader.return_value.read
    read.side_effect = [pd.DataFrame({"K": [1]}), pd.DataFrame({"K": [2]})]
    result = app.query_result(pd.DataFrame({"id": ["A", "B", "A", None, "O'H"]}), "KM")
    assert result["k"].tolist() == [1, 2]
    first, second = [call.kwargs["query"] for call in read.call_args_list]
    assert first.count("('A', 'B')") == 2
    assert second.count("('O''H')") == 2
    assert app.query_result(pd.DataFrame({"id": [None]}), "KM").empty
    assert read.call_count == 2


def test_remote_sql_delimiters():
    """Check exported remote templates without counting quoted or commented delimiters."""
    import re

    from vg2c.planner import plan_workflow

    for source in [*sorted((ROOT / "tests/fixtures").rglob("*.txt")), ROOT / "CSR_IAM_v2.txt"]:
        for query in plan_workflow(normalize(*load(source))).queries:
            if query.engine == "SQLite":
                continue
            sql = query.template["constants"]["SQL"]
            code = re.sub(r"'(?:''|[^'])*'|--[^\n]*|/\*.*?\*/", "", sql, flags=re.S)
            assert code.count("(") == code.count(")"), (source, query.module)
            assert "SQL_Get_CSV_List" not in code and "<<<" not in code


def test_statistical_aggregates():
    """Verify interpolation, sample deviation, singleton and null groups."""
    from vg2c.templates.query_init import run_sqlite
    from vg2c.templates.query_statistics import register_statistics

    values = pd.DataFrame({"k": ["a"] * 4 + ["b", "c"], "v": [1, 2, None, 7, 10, None]})
    result = run_sqlite(
        "SELECT P50(v), P75(v), STDEV(v) FROM samples GROUP BY k ORDER BY k",
        configure=register_statistics,
        samples=values,
    )
    assert result.iloc[0].tolist() == pytest.approx([2, 4.5, (31 / 3) ** 0.5])
    assert result.iloc[1, 0] == 10 and pd.isna(result.iloc[1, 2])
    assert result.iloc[2].isna().all()


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("0 4 2 1", ["4.0", "2.0", "0.0"]),
        ("0 4 2 1 N", ["0.0", "2.0", "4.0"]),
        ("1 2 0.5 1 N", ["1.0", "1.5", "2.0"]),
        ("0 2 0 1", []),
        ('2 5 1 1 Y "Version 1"', ["2"]),
    ],
)
def test_numeric_for_loop(tmp_path, offline, args, expected):
    """Test inclusive numeric iteration and case-insensitive SQL and file substitutions."""
    source = tool("{FOR-LOOP} " + args)
    source += block(
        "/ENGINE=SQLite\n/CSV=counter_<<<spf-loop-ctr-1>>>.csv",
        "SELECT '<<<SPF-LOOP-CTR-1>>>' AS counter, <<<spf-step-1-int>>> AS stride",
    )
    source += tool("{END-LOOP}")
    project = build(tmp_path, source)
    main = (project / "main.py").read_text()
    assert "for loop_1_counter in " in main and "legacy_win" not in main
    app = offline.load(project)
    observed = Mock(wraps=app.query_counter)
    app.query_counter = observed
    assert app.handle()[0]
    assert [c.args[0]["spf-loop-ctr-1"] for c in observed.call_args_list] == expected
    site = tmp_path / app.script_name / "KM"
    assert sorted(p.stem for p in site.rglob("counter_*.csv")) == sorted(
        "counter_" + v for v in expected
    )
    for value in expected:
        path = next(site.rglob("counter_" + value + ".csv"))
        assert path.read_text().splitlines()[1].split(",")[0] == value


def test_numeric_and_batch_loops(tmp_path, offline, monkeypatch):
    """Nest a batch under a numeric loop and continue only on explicitly trapped failures."""
    source = block("/ENGINE=SQLite\n/CSV=ids.csv", "SELECT 1 AS id UNION ALL SELECT 2")
    source += tool("{FOR-LOOP} 1 2 1 2 N") + tool("{RUN-LOOP} ids.csv slice.csv 1 Y")
    source += block(
        "/ENGINE=SQLite\n/TABLE=slice.csv\n/CSV=step.csv",
        "SELECT [id], <<<spf-loop-ctr-2-int>>> AS iteration FROM [slice]",
    )
    source += tool("SMARTAPPEND results.csv step.csv") + tool("{END-LOOP}") + tool("{END-LOOP}")
    app = offline.load(build(tmp_path, source))
    query = app.query_step

    def fail_first(frame, cfg):
        """Simulate a recoverable failure at the first input of each pass."""
        if frame["id"].iat[0] == 1:
            raise RuntimeError("mocked failure")
        return query(frame, cfg)

    monkeypatch.setattr(app, "query_step", fail_first)
    assert app.handle()[0]
    assert offline.logger.exception.call_count == 2
    output = next((tmp_path / app.script_name / "KM").rglob("results.csv"))
    assert pd.read_csv(output).values.tolist() == [[2, 1], [2, 2]]


def test_computed_expression_functions(tmp_path, offline):
    """Exercise scalar and grouped SQLite expressions in a generated query."""
    source = block(
        "/ENGINE=SQLite\n/CSV=expressions.csv",
        r"""
    CREATE TABLE sample(v, label);
    INSERT INTO sample VALUES (1,'AbC12'),(3,'AbC12'),(NULL,'AbC12');
    SELECT SPFRegexSearch('[a-z]+',label,2) AS found,
           SPFRegexReplace('[0-9]',label,'X',1,0) AS replaced,
           SPFPrepLikeValue('ab\_') AS escaped, SPFPrepLikeValue('a_b') AS wildcard,
           JsonValue(NULL) AS encoded, JsonKeyValPair('key',2) AS member,
           VAR(v) AS variance, P50(v) AS middle,
           CASE WHEN AVG(v) > 1 THEN UPPER(label) END AS computed
    FROM sample GROUP BY label
    """,
    )
    app = offline.load(build(tmp_path, source))
    assert app.query_expressions().iloc[0].tolist() == [
        "AbC",
        "AbCX2",
        r"ab\_%",
        "a_b",
        "null",
        '"key":2',
        2,
        2,
        "ABC12",
    ]


def test_lob_expression_scope(tmp_path, offline):
    """Decode a local blob while rejecting an output outside the current run."""
    source = block(
        "/ENGINE=SQLite\n/CSV=files.csv",
        "SELECT SPFWriteLOBToFile('SGk=', 'ok.bin') AS ok, "
        "SPFWriteLOBToFile('SGk=', '../outside.bin') AS denied",
    )
    app = offline.load(build(tmp_path, source))
    assert app.handle()[0]
    path = next((tmp_path / app.script_name / "KM").rglob("files.csv"))
    assert (path.parent / "ok.bin").read_bytes() == b"Hi"
    assert not (path.parent.parent / "outside.bin").exists()
    assert "Fail" in path.read_text()


def test_jmp_is_ignored(tmp_path, offline):
    """Exclude JMP utility, program and script assets while preserving unrelated writes."""
    source = tool("Chart-In-JMP.va ignored") + block("/JSL=Y", "ignored-code")
    source += block("/WRITE-FILE=Y\n/CSV=example.jsl", "ignored-code")
    assert parse(source) == []
    source += block("/WRITE-FILE=Y\n/CSV=keep.txt", "retained")
    project = build(tmp_path, source)
    assert not (project / "legacy_win.py").exists()
    assert all("ignored-code" not in path.read_text() for path in project.rglob("*.py"))
    assert offline.load(project).handle()[0]
    assert next((tmp_path / "NGICMPCS_MY_TASK").rglob("keep.txt")).read_text() == "retained"


def test_numeric_loop_condition_and_job_time(tmp_path, offline):
    """Compare numeric counters numerically and keep one UTC job time across passes."""
    source = tool("{FOR-LOOP} 9 11 1 3 N") + tool("{IF-THEN} <<<spf-loop-ctr-3>>> GT 9")
    source += block(
        "/ENGINE=SQLite\n/CSV=pass_<<<spf-loop-ctr-3-int>>>.csv",
        "SELECT datetime('<<<spf-job-start-gmt-time>>>') AS started, "
        "<<<spf-start-3>>> AS low, <<<spf-end-3>>> AS high, <<<spf-step-3>>> AS step",
    )
    source += tool("{END-IF}") + tool("{END-LOOP}")
    app = offline.load(build(tmp_path, source))
    assert app.handle()[0]
    files = sorted((tmp_path / app.script_name / "KM").rglob("pass_*.csv"))
    assert [f.name for f in files] == ["pass_10.csv", "pass_11.csv"]
    rows = pd.concat([pd.read_csv(f) for f in files])
    assert rows.started.nunique() == 1
    assert rows[["low", "high", "step"]].values.tolist() == [[9, 11, -1], [9, 11, 0]]
