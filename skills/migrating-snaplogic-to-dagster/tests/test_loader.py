import os
from pathlib import Path

import pytest

from snaplogic_to_dagster.inventory import scan
from snaplogic_to_dagster.loader import SlpError, load, parse

FIX = Path(__file__).parent / "fixtures"
CORPUS = Path(os.environ.get("SNAPLOGIC_CORPUS", Path.home() / "snaplogic-corpus" / "files"))


def test_real_scd2_sample():
    p = load(FIX / "scd2_s3_to_sf.slp")
    assert p.class_id == "com-snaplogic-pipeline" and p.class_version == 9
    assert len(p.snaps) >= 5 and p.links and not p.warnings
    scd2 = next(s for s in p.snaps if s.class_id == "com-snaplogic-snaps-elt-eltscd2")
    assert scd2.label == "ELT SCD2 - run2"
    assert scd2.settings["databaseName"].value == "BIGDATAQA" and not scd2.settings["databaseName"].expression
    assert scd2.account.ref_class_id == "com-snaplogic-snaps-elt-eltdatabaseaccount"
    assert scd2.account.label == "ELT Snowflake AWS"
    assert scd2.error_behavior == "fail"
    ids = {s.instance_id for s in p.snaps}
    assert all(l.src_id in ids and l.dst_id in ids for l in p.links)


def test_real_second_sample_parses():
    p = load(FIX / "load_azurewasb_to_sf.slp")
    # a single-snap pipeline: no links; the export carries no pipeline name (info.label is empty), SnapLogic names it by file/path
    assert len(p.snaps) == 1 and p.links == [] and p.name is None and not p.warnings
    assert p.snaps[0].class_id == "com-snaplogic-snaps-elt-eltload"


def test_fqid_shape_params_goto():
    p = load(FIX / "mini_pipeline.slp")
    assert (p.class_id, p.class_version, p.path_id) == ("com-snaplogic-pipeline", 9, "/org/proj/shared")
    assert [(x.key, x.default, x.data_type, x.required) for x in p.parameters] == [("limit", "10", "integer", True)]
    assert [l.is_goto for l in p.links] == [False, True] and p.links[1].label == "back"
    assert p.snap("b").settings["limit"].expression is True


def test_rejects_non_pipeline_and_bad_json(tmp_path):
    with pytest.raises(SlpError):
        parse({"hello": 1})
    bad = tmp_path / "x.slp"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(SlpError):
        load(bad)


def test_dangling_link_is_a_warning():
    doc = {"snap_map": {"a": {"class_id": "c", "instance_id": "a", "property_map": {}}},
           "link_map": {"l": {"src_id": "a", "dst_id": "zzz"}}}
    assert "zzz" in parse(doc).warnings[0]


def test_inventory_on_fixtures():
    inv = scan(FIX)
    assert inv.files == 3 and inv.snaps > 5 and inv.occurrences["com-snaplogic-snaps-elt-eltscd2"] >= 1


@pytest.mark.skipif(not CORPUS.is_dir(), reason="local corpus (~/snaplogic-corpus) not present")
def test_every_corpus_file_loads_or_is_known_bad():
    """The downloaded real corpus: every file is either parsed or fails with SlpError (10 files of the 2026-12-14 corpus are not pipeline exports); none crashes."""
    n_ok = n_bad = 0
    for f in sorted(CORPUS.glob("*.slp")):
        try:
            p = load(f)
        except SlpError:
            n_bad += 1
            continue
        n_ok += 1
        assert p.snaps is not None
        assert all(s.class_id != "<unknown>" for s in p.snaps), f.name
    assert n_ok >= 230 and n_bad <= 10
