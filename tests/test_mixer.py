# -*- coding: utf-8 -*-
"""Unit tests for songfile.mixer (audiomixer.xml gain/pan editing)."""
import pytest

from songfile import mixer
from songfile.song import _xml_root

XML = """<AudioMixer>
<AudioInputChannel gain="1" name="Channel01" label="IN"/>
<AudioTrackChannel gain="1" name="Channel01" label="Drums" mute="0" pan="0.5">
<Attributes x:id="Panner" panX1="0.5" panX2="0" panWidth="1" panMode="2" name="Panner"/>
</AudioTrackChannel>
<AudioTrackChannel gain="0.25" name="Channel02" label="Bass" mute="0" pan="0.5"/>
<AudioTrackChannel gain="1" name="Channel03" label="Bass" mute="0" pan="0.5"/>
</AudioMixer>"""


def test_scan_channels():
    channels = mixer.scan_channels(XML)
    assert len(channels) == 4
    assert channels[1].label == "Drums"
    assert channels[0].attrs.get("pan") is None


def test_format_value_daw_style():
    assert mixer.format_value(1) == "1"
    assert mixer.format_value(0) == "0"
    assert mixer.format_value(0.5) == "0.5"
    assert mixer.format_value(0.25) == "0.25"


def test_set_gain_by_label():
    new_text, results = mixer.apply_settings(
        XML, [{"label": "Drums", "gain": 0.5}])
    assert 'label="Drums" mute="0" pan="0.5"' in new_text
    assert 'gain="0.5" name="Channel01" label="Drums"' in new_text
    assert results[0]["gain_before"] == 1.0
    assert results[0]["gain_after"] == 0.5
    # Everything outside the one tag is byte-identical.
    assert new_text.replace('gain="0.5" name="Channel01" label="Drums"',
                            'gain="1" name="Channel01" label="Drums"') == XML


def test_set_gain_db():
    _, results = mixer.apply_settings(
        XML, [{"index": 1, "gain_db": -6.020599913279624}])
    assert results[0]["gain_after"] == pytest.approx(0.5, abs=1e-6)


def test_pan_scale_conversion():
    # The file stores pan inverted (stored 1.0 = hard left); the API
    # scale is intuitive (0 = left). T-086 evidence: raw 0.25 written
    # to a channel displayed as R50 in the DAW, raw 0.75 as L50.
    assert mixer.pan_to_stored(0.25) == 0.75
    assert mixer.pan_to_stored(1.0) == 0.0
    assert mixer.pan_from_stored(0.75) == 0.25
    assert mixer.pan_from_stored(0.5) == 0.5


def test_set_pan():
    new_text, results = mixer.apply_settings(
        XML, [{"kind": "AudioTrackChannel", "name": "Channel02", "pan": 0.25}])
    # Intuitive pan 0.25 (left of centre) is stored inverted as 0.75.
    assert 'label="Bass" mute="0" pan="0.75"' in new_text
    assert results[0]["pan_before"] == 0.5
    assert results[0]["pan_after"] == 0.25


def test_set_pan_writes_panner_too():
    # Current-format channels carry the operative pan in the Panner
    # child's panX1; the DAW writes both places and trusts panX1.
    new_text, results = mixer.apply_settings(
        XML, [{"label": "Drums", "pan": 0.25}])
    assert 'label="Drums" mute="0" pan="0.75"' in new_text
    assert 'x:id="Panner" panX1="0.75"' in new_text
    assert results[0]["panner_panX1_after"] == 0.75
    # The other channels' Panner (none) and tags stay untouched.
    assert new_text.count('panX1="0.75"') == 1


def test_describe_reports_intuitive_pan():
    xml = ('<AudioMixer><AudioTrackChannel gain="1" name="Channel01" '
           'label="Gtr L" pan="0.75"/></AudioMixer>')
    (channel,) = mixer.scan_channels(xml)
    assert channel.describe()["pan"] == 0.25


def test_pan_on_channel_without_pan_fails():
    with pytest.raises(ValueError):
        mixer.apply_settings(XML, [{"index": 0, "pan": 0.5}])


def test_ambiguous_label_fails():
    with pytest.raises(ValueError):
        mixer.apply_settings(XML, [{"label": "Bass", "gain": 1}])


def test_duplicate_selection_fails():
    with pytest.raises(ValueError):
        mixer.apply_settings(XML, [{"index": 1, "gain": 0.5},
                                   {"label": "Drums", "pan": 0.25}])


def test_noop_setting_fails():
    with pytest.raises(ValueError):
        mixer.apply_settings(XML, [{"index": 1}])


SONG_XML = b"""<Song xmlns:x="urn:presonus:x">
<MediaTrack name="Drums">
  <Attributes x:id="AutomationRegionList">
    <AutomationRegion title="Volume" identity="param:///AudioMixer/{AAAA}/volume">
      <Url x:id="points" type="1" url="media:///Envelopes/Drums/Volume.envelopex"/>
    </AutomationRegion>
    <AutomationRegion title="Pan" identity="param:///AudioMixer/{AAAA}/panL_R">
      <Url x:id="points" type="1" url="media:///Envelopes/Drums/Pan.envelopex"/>
    </AutomationRegion>
  </Attributes>
</MediaTrack>
<MediaTrack name="Bass">
  <Attributes x:id="AutomationRegionList">
    <AutomationRegion title="Something" identity="param:///Other/{BBBB}/volume"/>
  </Attributes>
</MediaTrack>
</Song>"""


def test_automation_by_track():
    root = _xml_root(SONG_XML)
    result = mixer.automation_by_track(root)
    assert result == {"Drums": {"volume": "Envelopes/Drums/Volume.envelopex",
                                "pan": "Envelopes/Drums/Pan.envelopex"}}
