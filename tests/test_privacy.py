"""House numbers must never reach the public dashboard."""
import pytest

import dashboard
import db
import privacy


@pytest.mark.parametrize("raw, public", [
    ("1234, Sample Road, XYZ", "Sample Road, XYZ"),
    ("12.345 Sample Road", "Sample Road"),
    ("12-345, Sample Drive, Exampleville", "Sample Drive, Exampleville"),
    ("Grocer 123-45th Sample Road", "Grocer Sample Road"),
    ("1234-E69 Street", "E69 Street"),
    ("1234 West 47", "West 47"),
    ("1234E72", "E72"),
    ("123 E 109", "E 109"),
    ("1234, West 116th", "West 116th"),
    ("480 East 131st Street", "East 131st Street"),
    ("1234 North Sample Drive, Apartment 100", "North Sample Drive"),
    ("12345 Sample Road, Example Care Center, Room 10",
     "Sample Road, Example Care Center"),
    ("1234 Block", "Block"),
    ("1234", ""),
    ("Apartment 100", ""),
    (None, ""),
])
def test_house_numbers_leave_the_location(raw, public):
    assert privacy.public_location(raw) == public


@pytest.mark.parametrize("location", [
    "West 47th Street", "I-480 East at I-71 North", "480 East and 71 North",
    "State Route 176 South near Brook Park", "4800 block of Sample Road", "South Euclid",
])
def test_street_and_highway_numbers_stay(location):
    assert privacy.public_location(location) == location


def test_summary_loses_every_address_but_keeps_the_facts():
    raw = ("[09:25] Medical Response — 1234 Sample Road, Exampleville — EMS responded to the library at "
           "1234 Sample Road, Apartment 4, for a 40-year-old person. Medic 17 reported a 2020 Dodge Dart outside.")
    assert privacy.public_summary(raw) == (
        "[09:25] Medical Response — Sample Road, Exampleville — EMS responded to the library at "
        "Sample Road, for a 40-year-old person. Medic 17 reported a 2020 Dodge Dart outside.")


def test_summary_with_only_a_number_for_a_location():
    assert privacy.public_summary("[01:00] Alarm — 1234 — Units responded.") == (
        "[01:00] Alarm — Location withheld — Units responded.")


@pytest.mark.parametrize("sentence, public", [
    ("Officers went to a diner (1234 Sample) today.", "Officers went to a diner (Sample) today."),
    ("Units were sent to the 1234 Sample Creek area.", "Units were sent to the Sample Creek area."),
    ("The caller at 1234 Samplebrook hung up.", "The caller at Samplebrook hung up."),
    ("A crash involving a black sedan and 2013 Hyundai.", "A crash involving a black sedan and 2013 Hyundai."),
])
def test_sentences_without_a_street_suffix(sentence, public):
    assert privacy.public_summary(sentence) == public


@pytest.mark.parametrize("sentence, public", [
    ("A blue sedan (plate ABC-1234) was stolen.", "A blue sedan (plate withheld) was stolen."),
    ("The vehicle's license plate is ABC-1234.", "The vehicle's license plate is withheld."),
    ("It has Ohio plate ABC 1234 and a dent.", "It has Ohio plate withheld and a dent."),
    ("Its plate, Adam Boy Charles 1234, came back stolen.", "Its plate withheld, came back stolen."),
    ("The plate was reported as 123-ABC; units advised.", "The plate was reported as withheld; units advised."),
    ("It has a Tennessee license plate (ABC-123).", "It has a Tennessee license plate withheld."),
    ("A plate ending in 123 was reported.", "A plate ending in withheld was reported."),
    ("A car, ABC-1234, was seen.", "A car, (plate withheld), was seen."),
    ("Officers ran plates on a 2008 Ford.", "Officers ran plates on a 2008 Ford."),
    ("A car with a Kentucky license plate was reported at 80 mph.",
     "A car with a Kentucky license plate was reported at 80 mph."),
])
def test_license_plates_are_withheld(sentence, public):
    assert privacy.public_summary(sentence) == public


def test_map_pin_moves_off_the_house():
    assert privacy.public_point(41.50217, -81.69933) == (41.5, -81.7)


def test_dashboard_page_has_no_house_number_or_exact_pin(tmp_db, tmp_path, monkeypatch):
    raw = "Medic 1 respond to 1234 Sample Road"
    db.save_incident({
        "type": "Medical Response", "location": "1234 Sample Road",
        "summary": "[09:25] Medical Response — 1234 Sample Road, Exampleville — EMS went to 1234 Sample Road.",
        "raw_transcript": raw, "transcript_hash": db.transcript_hash(raw),
        "lat": 41.50217, "lon": -81.69933,
    })
    page = tmp_path / "dashboard.html"
    monkeypatch.setattr(dashboard, "DASHBOARD_FILE", page)
    monkeypatch.setattr(dashboard, "STREAM_STATUS_FILE", tmp_path / "status.json")
    monkeypatch.setattr(dashboard, "_publish_dashboard", lambda: None)
    dashboard.generate()
    html = page.read_text(encoding="utf-8")
    assert "Sample Road, Exampleville" in html
    for private in ("1234", "41.50217", "81.69933"):
        assert private not in html
