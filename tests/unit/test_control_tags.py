from services.control_tags import TagStreamParser, find_modes, find_signals, strip_tags


def run(parser, chunks):
    events = []
    for c in chunks:
        events += parser.feed(c)
    return events + parser.flush()


def text_of(events):
    return "".join(e[1] for e in events if e[0] == "text")


def test_mode_tag_is_parsed_and_stripped():
    events = run(TagStreamParser(), ["[MODE:STEALTH] Stay quiet."])
    assert ("mode", "STEALTH", None) in events
    assert text_of(events).strip() == "Stay quiet."


def test_decoy_persona():
    assert find_modes("[MODE:DECOY:brother] Hey!") == [("DECOY", "brother")]
    assert find_modes("[MODE:DECOY] Hey!") == [("DECOY", None)]


def test_call_and_timer_signals():
    assert find_signals("Lock the door. [SIGNAL:CALL]") == ["CALL"]
    assert find_signals("[SIGNAL:TIMER] Go now.") == ["TIMER"]
    assert find_signals("No tags here.") == []


def test_unknown_signal_is_stripped_but_not_reported():
    events = run(TagStreamParser(), ["Okay. [SIGNAL:NOPE] Done."])
    assert not [e for e in events if e[0] == "signal"]
    assert "[" not in text_of(events)


def test_tag_split_across_chunks_is_never_spoken():
    chunks = ["Head somewhere bright. [SIG", "NAL:CA", "LL] Keep walking."]
    events = run(TagStreamParser(), chunks)
    assert ("signal", "CALL") in events
    spoken = text_of(events)
    assert "SIGNAL" not in spoken and "[" not in spoken
    assert "Keep walking." in spoken


def test_strip_tags_removes_all_tags():
    assert strip_tags("[MODE:MEDICAL] Cool it. [SIGNAL:TIMER]") == "Cool it."
