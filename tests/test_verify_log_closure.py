"""Verification must keep failed assertions without reproducing HTTP headers."""

import json
import sys
from xml.etree import ElementTree as ET

import pytest

from scripts import verify


def test_failed_verification_keeps_diagnostics_without_browser_headers(
    tmp_path, monkeypatch, capsys
):
    out = tmp_path / "checks"
    monkeypatch.setattr(verify, "OUT", out)
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    body = """request log
  - CoOkie: fdg=fixture-cookie; other=fixture-secondary
  - X-Csrf-Token: fixture-csrf
  - AUTHORIZATION: Bearer fixture-authorization
  - Set-Cookie: fdg=fixture-reply
  - {'x-csrf-token': 'fixture-mapping'}
  - Keep: ordinary
assert claim_count == 1"""
    script = tmp_path / "failure.py"
    script.write_text(
        """from xml.etree import ElementTree as ET
import sys
message=%r
suite=ET.Element('testsuite',tests='1',errors='0',failures='1',skipped='0')
case=ET.SubElement(suite,'testcase',name='test_receipt',classname='local')
ET.SubElement(case,'failure',message=message).text=message
ET.SubElement(case,'system-err').text=message
ET.ElementTree(suite).write('checks/backend.xml',encoding='utf-8')
print(message,file=sys.stderr)
raise SystemExit(7)
"""
        % body
    )
    monkeypatch.setattr(
        verify, "steps", lambda _: [("backend", [sys.executable, str(script)])]
    )
    assert verify.run_checks(str(tmp_path / "data")) == 1
    assert json.loads((out / "summary.json").read_text())["status"] == "failed"
    tree = ET.parse(out / "backend.xml")
    assert tree.getroot().get("failures") == "1"
    for text in (
        capsys.readouterr().out,
        (out / "backend.log").read_text(),
        tree.find(".//failure").text,
        tree.find(".//failure").get("message"),
        tree.find(".//system-err").text,
    ):
        assert "fixture-" not in text
        assert (
            "ordinary" in text
            and "assert claim_count == 1" in text
            and "request log" in text
        )


def test_scrubbing_partial_xml_does_not_turn_an_interrupted_run_into_a_pass(tmp_path):
    path = tmp_path / "backend.xml"
    path.write_text("<testsuite><testcase><failure>\nCookie: synthetic-header\n正文")
    with pytest.raises(ValueError, match="不完整"):
        verify.redact_suite(path)
    assert "synthetic-header" not in path.read_text() and "正文" in path.read_text()
    with pytest.raises(ET.ParseError):
        verify.check_suite(path)


def test_scrubbing_maintains_unicode_test_names_and_failed_counts(tmp_path):
    path = tmp_path / "suite.xml"
    path.write_text(
        '<testsuite tests="1" failures="1" skipped="0" errors="0"><testcase name="核对客户回执" classname="a"><failure message="原断言">未通过\nX-Csrf-Token: synthetic-header\n请求失败</failure></testcase></testsuite>'
    )
    verify.redact_suite(path)
    element = ET.parse(path).find(".//testcase")
    assert element.get("name") == "核对客户回执"
    assert element.find("failure").get("message") == "原断言"
    assert element.find("failure").text == "未通过\nX-Csrf-Token: [redacted]\n请求失败"
    with pytest.raises(ValueError):
        verify.check_suite(path)
