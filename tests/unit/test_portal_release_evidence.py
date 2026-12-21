from xml.etree import ElementTree

import pytest

from scripts.check_portal_journeys import check, required_cases


def test_portal_evidence_requires_every_case(tmp_path):
    cases = required_cases()
    suite = ElementTree.Element("testsuite")
    report = tmp_path / "results.xml"
    for name in cases:
        ElementTree.SubElement(suite, "testcase", name=name)
    tree = ElementTree.ElementTree(suite)
    tree.write(report)
    check([report])
    ElementTree.SubElement(suite[-1], "skipped")
    tree.write(report)
    with pytest.raises(ValueError, match="incomplete"):
        check([report])
    suite.remove(suite[-1])
    tree.write(report)
    with pytest.raises(ValueError, match="Missing portal cases"):
        check([report])
