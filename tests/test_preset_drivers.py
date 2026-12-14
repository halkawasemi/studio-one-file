"""Synthetic fixtures for the state layouts observed in TASK-SOF-002."""
import struct
import zlib
from zipfile import ZipFile

import pytest

from songfile import mcp_tools, preset_drivers as drivers, vstpreset
from test_vstpreset import _vstpreset


HOST = b"\0" * 8 + b"JUCEPrivateData" + b"host-tail"


def vstw(payload):
    head = bytearray(176)
    head[:4] = b"VstW"
    head[16:20] = b"CcnK"
    head[24:28] = b"FBCh"
    struct.pack_into(">I", head, 20, len(head) + len(payload) - 24)
    struct.pack_into(">I", head, 172, len(payload))
    return bytes(head) + payload


def juce_xml(xml):
    return b"VC2!" + struct.pack("<I", len(xml)) + xml + b"\0"


def modo(xml):
    def record(data):
        blob = juce_xml(data)
        size = len(blob) + 1
        width = 1 if size < 256 else 2
        return bytes([width]) + size.to_bytes(width, "little") + b"\x08" + blob

    return vstw(b"H" * 13 + record(b"<Main/>") + b"other" + record(xml) + HOST)


def omnisphere(xml):
    return struct.pack("<6I", 999999999, 0, 1, 0, len(xml) + 1, 0) + xml + b"\0" * 5


def scaler(xml):
    return juce_xml(xml) + HOST


def waves(xml, adjustment=4):
    end = 28 + len(xml)
    return (struct.pack(">7I", end + adjustment, 3, 1, 0, 0, len(xml), 0)
            + xml + b"waves-tail")


def falcon(xml, level=6):
    head = b"UVI4" + struct.pack("<II", 1, len(xml))
    return vstw(head + zlib.compress(xml, level) + HOST)


@pytest.mark.parametrize(
    "driver, build, payload, path, key",
    [
        (drivers.ModoBassDriver, modo, b'<bass value="1" other="2"/>', "bass", "value"),
        (drivers.OmnisphereDriver, omnisphere, b"<SynthMaster value='1' other='2'/>\n",
         "SynthMaster", "value"),
        (drivers.ScalerDriver, scaler, b'<Scaler><State value="1" other="2"/></Scaler>',
         "Scaler/State", "value"),
        (drivers.VitalDriver, lambda data: vstw(data + b"\0" * 9 + HOST),
         b'{"settings": { "value" : 1, "other": 2 }, "version": "synthetic"}',
         "settings", "value"),
        (drivers.UjamDriver, lambda data: data + HOST,
         b'{"dsp_settings":[{"value":1,"other":2}]}', "dsp_settings/0", "value"),
        (drivers.WavesDriver, waves,
         b'<PresetChunkXMLTree><Parameters Type="RealWorld">* 1\n 2</Parameters>'
         b'<Parameters Type="Display">1 2</Parameters></PresetChunkXMLTree>\n',
         "PresetChunkXMLTree/Parameters", "1"),
        (drivers.FalconDriver, falcon, b'<UVI4><Engine value="1" other="2"/></UVI4>',
         "UVI4/Engine", "value"),
    ],
)
def test_driver_edits_only_target_and_lengths(driver, build, payload, path, key):
    comp = build(payload)
    class_id = driver.class_ids[0]
    instance = drivers.find_driver(class_id.lower(), comp)
    assert isinstance(instance, driver)
    assert drivers.find_driver("A" * 32, comp) is None
    assert drivers.find_driver(class_id, b"unrelated data") is None
    assert drivers.find_driver(class_id, b"PlugVersion 1\nSAMPLER {\n}\n") is None

    before = instance.list_params(comp)
    out, change = instance.set_param(comp, path, key, "-12.5")
    assert out == build(payload.replace(b"1", b"-12.5", 1))
    assert change["delta_bytes"] == len(out) - len(comp)
    target = next(p for p in before if (p["path"], p["key"]) == (path, key))
    assert change["before"] == target["value"] == "1"
    target["value"] = "-12.5"
    assert instance.list_params(out) == before
    assert instance.set_param(comp, path, key, "1")[0] == comp
    assert instance.set_param(out, path, key, "1")[0] == comp
    with pytest.raises(drivers.PresetDriverError, match="parameter not found"):
        instance.set_param(comp, path, key, "0", occurrence=-1)


def test_xml_occurrences_and_escaping():
    driver = drivers.ScalerDriver()
    comp = scaler(b'<Scaler><State key="a&amp;b"/><State key=\'old\'/></Scaler>')
    value = "\"'é &<>\t\n\r"
    out, change = driver.set_param(comp, "Scaler/State", "key", value, occurrence=1)
    assert change["before"] == "old"
    assert b'key="a&amp;b"' in out
    assert [p["value"] for p in driver.list_params(out)] == ["a&b", value]
    with pytest.raises(drivers.PresetDriverError, match="invalid XML"):
        driver.set_param(comp, "Scaler/State", "key", "\0")


def test_modo_record_size_can_grow_and_shrink_by_a_byte():
    driver = drivers.ModoBassDriver()
    one_byte_length = b'<bass value="1"/>' + b" " * 228
    comp = modo(one_byte_length)
    out, change = driver.set_param(comp, "bass", "value", "12")
    assert change["delta_bytes"] == 2
    assert out == modo(one_byte_length.replace(b"1", b"12"))
    assert driver.set_param(out, "bass", "value", "1")[0] == comp


def test_json_preserves_token_types_and_escaped_paths():
    driver = drivers.UjamDriver()
    comp = (b'{"dsp_settings":[{"a/b": {"~": true, "~":false}, "text":"old", "n":1e-2}]}'
            + HOST)
    before = driver.list_params(comp)
    assert [(p["path"], p["key"], p["value"], p["occurrence"]) for p in before[:2]] == [
        ("dsp_settings/0/a~1b", "~", "true", 0), ("dsp_settings/0/a~1b", "~", "false", 1)]
    out, _ = driver.set_param(comp, "dsp_settings/0/a~1b", "~", "true", occurrence=1)
    assert out == comp.replace(b":false", b":true")
    out, _ = driver.set_param(comp, "dsp_settings/0", "text", '"new"')
    assert out == comp.replace(b'"old"', b'"\\"new\\""')
    with pytest.raises(drivers.PresetDriverError, match="invalid value"):
        driver.set_param(comp, "dsp_settings/0", "n", "NaN")


def test_waves_skips_placeholders_and_disambiguates_setups():
    xml = (b'<PresetChunkXMLTree><Parameters Type="RealWorld">1 * 2</Parameters>'
           b'<Parameters Type="RealWorld">3 * 4</Parameters></PresetChunkXMLTree>')
    comp = waves(xml, adjustment=0)
    driver = drivers.WavesDriver()
    before = driver.list_params(comp)
    assert [(p["key"], p["occurrence"]) for p in before] == [
        ("0", 0), ("2", 0), ("0", 1), ("2", 1)]
    out, _ = driver.set_param(comp, before[-1]["path"], "2", "4.25", occurrence=1)
    assert out == waves(xml.replace(b"* 4", b"* 4.25"), adjustment=0)
    with pytest.raises(drivers.PresetDriverError):
        driver.set_param(comp, before[-1]["path"], "2", "*")


def test_falcon_reads_but_refuses_nonreproducible_stream():
    xml = b'<UVI4><Engine gain="1"/></UVI4>'
    comp = falcon(xml, level=0)
    driver = drivers.find_driver(drivers.FalconDriver.class_ids[0], comp)
    assert driver.list_params(comp)[0]["value"] == "1"
    with pytest.raises(drivers.PresetDriverError, match="read-only"):
        driver.set_param(comp, "UVI4/Engine", "gain", "2")


def test_invalid_lengths_and_xml_are_rejected():
    driver = drivers.ScalerDriver()
    invalid = bytearray(scaler(b"<Scaler value='1'/>"))
    invalid[4] += 1
    assert not driver.matches(driver.class_ids[0], bytes(invalid))
    xml = b'<!DOCTYPE Scaler [<!ENTITY x "ignored">]><Scaler value="&x;"/>'
    assert not driver.matches(driver.class_ids[0], scaler(xml))


def test_container_retains_nonzero_chunks_gaps_and_suffix():
    data = bytearray(_vstpreset(b"old"))
    preset = vstpreset.parse_vstpreset(data)
    list_offset = preset.list_offset + 3
    data[preset.chunk("Info").offset:preset.chunk("Info").offset] = b"GAP"
    data[list_offset:list_offset] = b"BEFORE-LIST"
    list_offset += len(b"BEFORE-LIST")
    struct.pack_into("<q", data, 40, list_offset)
    struct.pack_into("<q", data, list_offset + 8 + 2 * 20 + 4,
                     preset.chunk("Info").offset + 3)
    data.extend(b"AFTER-LIST")
    preset = vstpreset.parse_vstpreset(bytes(data))
    assert preset.rebuild({}) == data
    updated = vstpreset.parse_vstpreset(preset.rebuild({"Comp": b"longer"}))
    assert updated.chunk_bytes("Info") == preset.chunk_bytes("Info")
    assert b"longerGAP<Info>" in updated.data
    assert updated.data[updated.list_offset - 11:updated.list_offset] == b"BEFORE-LIST"
    assert updated.data.endswith(b"AFTER-LIST")


def test_mcp_reads_and_writes_new_song(tmp_path):
    source, dest = tmp_path / "source.song", tmp_path / "out.song"
    entry = "Presets/Synths/1 - Test.vstpreset"
    comp = scaler(b'<Scaler><Settings gain="1"/></Scaler>')
    data = _vstpreset(comp, drivers.ScalerDriver.class_ids[0].encode("ascii"))
    with ZipFile(source, "w") as song:
        song.writestr(entry, data)
        song.writestr("Devices/untouched", b"unchanged")
    params = mcp_tools.get_preset_params(source, entry, "Scaler/Settings")
    assert params["total"] == 1
    assert params["params"][0]["value"] == "1"
    result = mcp_tools.set_preset_param(source, dest, entry, "Scaler/Settings", "gain", "0.25")
    assert result["readback_value"] == "0.25"
    assert result["verified"]["only_intended_changed"]
    assert result["verified"]["entries_differing"] == [entry]
    with pytest.raises(FileExistsError):
        mcp_tools.set_preset_param(source, dest, entry, "Scaler/Settings", "gain", "0.5")
