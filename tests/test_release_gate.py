"""The acceptance runner must not report a partial execution as a pass."""

import xml.etree.ElementTree as ET

import pytest

from scripts.verify import check_suite


def report(tmp_path, names):
    root = ET.Element("testsuites")
    suite = ET.SubElement(
        root, "testsuite", tests=str(len(names)), skipped="0", failures="0", errors="0"
    )
    for name in names:
        ET.SubElement(suite, "testcase", classname="checks.sample", name=name)
    path = tmp_path / "suite.xml"
    ET.ElementTree(root).write(path)
    return path


@pytest.mark.parametrize("names", [[], ["same", "same"]])
def test_empty_or_duplicate_ids_fail(tmp_path, names):
    with pytest.raises(ValueError):
        check_suite(report(tmp_path, names))


@pytest.mark.parametrize("flag", ["skipped", "failure", "error"])
def test_nonpassing_case_fails_even_if_outer_counts_claim_success(tmp_path, flag):
    path = report(tmp_path, ["test_1"])
    tree = ET.parse(path)
    ET.SubElement(tree.find("testsuite/testcase"), flag)
    tree.write(path)
    with pytest.raises(ValueError):
        check_suite(path)


def test_discrepancy_skips_and_counts_across_routes(tmp_path):
    path = report(tmp_path, ["sample[390]", "sample[1440]"])
    counts, cases = check_suite(path)
    assert counts == {"tests": 2, "skipped": 0, "failures": 0, "errors": 0}
    assert len(cases | check_suite(path)[1]) == 2
    for attribute, value in (("tests", "3"), ("skipped", "1")):
        tree = ET.parse(report(tmp_path, ["sample[390]", "sample[1440]"]))
        tree.find("testsuite").set(attribute, value)
        tree.write(path)
        with pytest.raises(ValueError):
            check_suite(path)
