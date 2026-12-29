"""Offline checks. Import generated code only with all external boundaries replaced."""

import ast
import csv
import importlib
import os
import py_compile
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pandas as pd
import pytest

from vg2c import convert_file, vg2_bridge
from vg2c.cli import main
from vg2c.generator import TEMPLATES, ops_catalog
from vg2c.normalizer import share
from vg2c.parser import parse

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
    assert (" ops.py " in docker) == ops.exists()
    for template, file in (("aed.py", "aed.py"), ("query_init.py", "query/__init__.py")):
        assert (project / file).read_text() == (TEMPLATES / template).read_text()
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
        ast.parse(text)
        py_compile.compile(str(path), doraise=True)
    source = (project / "main.py").read_text()
    assert ("import ops" in source) == ops.exists()
    calls = [
        node.func.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "ops"
    ]
    if ops.exists():
        definitions = ast.parse(ops.read_text()).body
        assert all(isinstance(fn, ast.FunctionDef) for fn in definitions)
        assert sorted(fn.name for fn in definitions) == sorted(set(calls))
    else:
        assert not calls
    assert '@email_on_exception(extra_title=f"[icmpcs-soims]{script_name}")' in source
    assert 'if __name__ == "__main__":' in source and "finally:" in source
    assert "def handle(job_id=None, context=None, header=None, body=None)" in source
    assert 'return True, "Workflow completed", ""' in source
    assert 'cfg.get("dATTB") == "Y"' in (project / "aed.py").read_text()


def test_parser_and_output_guard(tmp_path):
    text = block("/NODE=KM.MARS\n/PW=secret\n/CSV=Result.csv", "SELECT 'a=b' FROM @[]@F")
    query, copy = parse(text + tool(r'@EXEDIR@\SPFCopy.bat "a b.csv" ".\" "N"'))
    assert query.body == "SELECT 'a=b' FROM @[]@F" and "PW" not in query.options
    assert copy.args == ["a b.csv", ".\\", "N"]
    assert parse(text.split("\n", 1)[1])[0] == query
    project = build(tmp_path, text)
    assert project.name == "NGICMPCS_MY_TASK"
    assert "secret" not in (project / "query/result.py").read_text()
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

    monkeypatch.setattr(vg2_bridge, "subprocess", SimpleNamespace(run=export))
    with pytest.raises(ValueError, match="nonempty"):
        convert_file(path)
    project = convert_file(path, script_name="NGICMPCS_Demo")
    assert project.name == "NGICMPCS_DEMO"
    assert (project / "query/lot_for_csr.py").exists()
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
    assert source.count('load_site_var("CSRPATH")') == 1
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
    mail, client = Mock(), Mock()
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
        "pylog": SimpleNamespace(icmpcslog=Mock()),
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

    yield SimpleNamespace(load=load, data=data, mail=mail, client=client)
    for name in list(sys.modules):
        if name in ("main", "aed", "query", "legacy_win", "ops") or name.startswith("query."):
            sys.modules.pop(name)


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
    assert all(dep not in source for dep in ("pandas", "datasyncx", "jinja2", "shutil"))
    assert offline.load(project).handle()[0]
    work = next((project / "KM/output").iterdir())
    assert (work / "unpacked/note.txt").read_text() == "abc"
    with pytest.raises(TimeoutError):
        ops_catalog.wait_file(work / "missing", 0)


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
    from vg2c.templates import aed, query_init

    monkeypatch.setenv("password", "offline-test")
    monkeypatch.setenv("offline", "before")
    assert query_init.creds()["username"] == "offline"
    assert os.environ["offline"] == "offline-test"
    assert aed.lot_release("lot", "op", "note") == {}
    offline.client.assert_not_called()
    path = tmp_path / "rows.csv"
    rows = pd.DataFrame({"id": ["01", "02"]})
    ops_catalog.smart_append(path, rows, pd.DataFrame({"id": ["02", "03"]}))
    assert path.read_text().splitlines() == ["id", "01", "02", "03"]


def test_real_workflow_offline(tmp_path, offline):
    project = convert_file(ROOT / "CSR_IAM_v2.txt", tmp_path / "app")
    review(project)
    app = offline.load(project)
    mars, aries = offline.data.MarsReader.return_value, offline.data.AriesReader.return_value
    mars.read.return_value = pd.DataFrame()
    aries.read.return_value = pd.DataFrame()
    assert app.handle() == (True, "Workflow completed", "")
    site = tmp_path / app.script_name / "KM"
    config = site / "CONFIG/config.txt"
    config.write_text("Parameter,Value\ndCSR,Y\ndMWF,Y\ndATTB,N\ndCCB,X\ndHNote,T\ndHCat,A\n")
    (site / "CONFIG/email_list.txt").write_text("test@example.invalid")
    mars.read.return_value = pd.DataFrame(
        [dict(LOT_1="001", OPERATION_1="2303", NEWQTY1=5, PATCH_SLI="X", INTERPOSER_SLI="Y")]
    )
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
    assert app.handle()[0]
    assert ":schema.F_LotHist" in mars.read.call_args.kwargs["query"]
    assert "('001')" in aries.read.call_args.kwargs["query"]
    assert offline.mail.call_args.kwargs["receiver"] == ["test@example.invalid"]
    assert "001" in offline.mail.call_args.kwargs["mail_content"]
    assert (site / "HIST/HIST.txt").read_text().splitlines() == ["Lot_NCORisk", "001"]
    assert (
        next((tmp_path / "csr").glob("RESULT_*.csv"))
        .read_text()
        .splitlines()[1]
        .startswith("001,Y,001,")
    )
    assert len(list((tmp_path / "mms").glob("*_output.pickle.csv"))) == 1
    assert app.handle()[0] and offline.mail.call_count == 1
    mars.read.side_effect = RuntimeError("offline")
    assert app.handle() == (False, "Workflow failed", "RuntimeError")
    with (site / "VF_CE.txt").open() as stream:
        log = list(csv.reader(stream))
    assert len(log) == 4 and log[-1][2:] == ["KM", "Y", "Y", "N"] and "+08:00" in log[-1][0]
    assert not list(site.rglob("*.tab"))
    query = sys.modules["query"]
    values = query.sql_in_list(pd.Series(["a'b", *range(1000)]), "id IN")
    assert values.count("OR id IN") == 1 and "'a''b'" in values
    assert query.sql_in_list(pd.Series([], dtype=str), "id IN") == "(NULL)"


def test_aed_gating_and_positional_test_calls(tmp_path, offline, monkeypatch):
    app = offline.load(build(tmp_path, block("/ENGINE=SQLite\n/CSV=some.csv", "SELECT 1")))
    aed = app.aed
    with aed.actions({"dATTB": "N"}):
        assert aed.lot_set_attr("a", "b", "c") == {}
    with aed.actions({"dATTB": "Y"}):
        assert aed.lot_hold("a", "b", "c", "d", enabled=False) == {}
        offline.client.assert_not_called()
        aed.lot_set_attr("a", "b", "c")
    offline.client.assert_called_once_with(facility="A15")
    offline.client.return_value.lot_set_attr.assert_called_once_with("a", "b", "c")
    helper = Mock()
    monkeypatch.setenv("ENV_MODE", "test")
    monkeypatch.setitem(sys.modules, "function", SimpleNamespace(Function_import=helper))
    aed.lot_status("123")
    helper.assert_called_once_with(facility="KM")
    remote = helper.return_value.import_remote_method
    remote.assert_called_once_with("utils.aed_api", "AEDAPIClient", "lot_status")
    remote.return_value.assert_called_once_with("123")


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
    assert not (project / "ops.py").exists()
    assert "shutil.copy2(" in (project / "main.py").read_text()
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
    code = (first / "query/rows.py").read_text()
    assert "OracleReader" in code and 'load_site_var("OASYS")[site]' in code
    assert 'rows.to_sql("t0", conn, index=False)' in (first / "query/final.py").read_text()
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
    assert len(code.splitlines()) < 750
    assert not (project / "legacy_win.py").exists()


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
        assert {"parmi_ipm_rawdata.py", "parmi_ipm.py", "lot_for_csr.py"} <= {
            p.name for p in (project / "query").glob("*.py")
        }
