"""Recognize workflow idioms before rendering the business steps."""

import keyword
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PureWindowsPath

from ..source.spfsql import Task

CSV_LIST = re.compile(
    r'SQL_Get_CSV_List\(\s*"([^"]+)"\s*,\s*"?([^",]+?)"?\s*,\s*"([^"]+)"\s*\)', re.I
)
CROSS = re.compile(r"CrossTab->\[\[(\w+),\d+;:[YN]\]\]", re.I)
SWITCHES = {"DCSR": "dCSR", "DMWF": "dMWF", "DATTB": "dATTB"}
SHARES = {
    "sh_shares/icatch/csr": "CSRPATH",
    "mms/signaltracer/icmpcs": "MIPPATH",
    "toollog/logs": "TOOLLOG",
}


def identifier(value: str) -> str:
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    name = re.sub("[^A-Za-z0-9]+", "_", value).strip("_").lower() or "workflow"
    return "step_" + name if name[0].isdigit() or keyword.iskeyword(name) else name


def key(path: str) -> str:
    return str(PureWindowsPath(path)).lower()


def share(path: str) -> tuple[str, str]:
    path = path.replace("\\", "/")
    for marker, variable in SHARES.items():
        match = re.search(rf"(?:/{marker}|<<<{variable}>>>)(?:/|$)", path, re.I)
        if match:
            return variable, path[match.end() :]
    match = re.search(
        r"(?:/ICM_PCS|<<<IREPOP>>>)/[^/]+/(?:[A-Z]{2}|<<<CL_SITE>>>)(?:/|$)", path, re.I
    )
    if match:
        return "site_dir", path[match.end() :]
    return "", path


def tables(task: Task) -> Iterator[tuple[str, str]]:
    for source in task.options.get("TABLE", "").split(","):
        if source.strip():
            file, _, alias = source.strip().rpartition(":")
            if not file or len(file) == 1:
                file, alias = source.strip(), PureWindowsPath(source.strip()).stem
            yield file, alias


@dataclass
class Stage:
    query: Task
    name: str = ""

    @property
    def output(self) -> str:
        return self.query.output


@dataclass
class Action:
    kind: str
    source: str
    fields: dict[str, str]


JoinKeys = tuple[str, str, list[tuple[str, ...]]]


def merge_keys(task: Task) -> JoinKeys | None:
    """Only replace a projection over a single equijoin, never filtered business SQL."""
    sql = task.body
    if (
        not task.sqlite
        or not CROSS.search(sql)
        or re.search(r"\b(WHERE|GROUP BY|UNION|CASE|HAVING|ORDER BY|LIMIT)\b", sql, re.I)
    ):
        return None
    match = re.search(
        r"FROM\s+\[([^\]]+)\]\s+(\w+)\s+LEFT(?: OUTER)? JOIN\s+\[([^\]]+)\]\s+(\w+)\s+ON\s+(.+)",
        sql,
        re.I | re.S,
    )
    if not match or len(re.findall(r"\bJOIN\b", sql, re.I)) != 1:
        return None
    a, b = match[2], match[4]
    pairs = []
    for condition in re.split(r"\s+AND\s+", match[5].strip().rstrip(";"), flags=re.I):
        pair = re.fullmatch(rf"{a}\.\[(\w+)\]\s*=\s*{b}\.\[(\w+)\]", condition.strip(), re.I)
        if not pair:
            return None
        pairs.append((pair[1].lower(), pair[2].lower()))
    return match[1].lower(), match[3].lower(), list(zip(*pairs, strict=True))
