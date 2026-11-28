from api.stats.metrics import gauge


def test_gauge_escapes_label_values() -> None:
    lines = gauge("x", "help", [({"name": 'a "b"\\c\nd', "id": 1}, 2)])
    assert lines == [
        "# HELP x help",
        "# TYPE x gauge",
        'x{name="a \\"b\\"\\\\c\\nd",id="1"} 2',
    ]
