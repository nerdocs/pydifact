import os
import warnings

import pytest

from pydifact.exceptions import EDISyntaxError, NonConformantEDIWarning
from pydifact.parser import Parser
from pydifact.segmentcollection import Interchange

path = os.path.dirname(os.path.realpath(__file__)) + "/data"

UNB_V4 = "UNB+UNOA:4+SENDER+RECIPIENT+20240101:1200+REF1'UNZ+0+REF1'"
UNB_V3 = "UNB+UNOA:3+SENDER+RECIPIENT+240101:1200+REF1'UNZ+0+REF1'"


def test_content_before_una_warns():
    with pytest.warns(NonConformantEDIWarning, match="content before the UNA"):
        Interchange.from_file(f"{path}/sage_coala.ped")


def test_leading_whitespace_before_una_warns():
    with pytest.warns(NonConformantEDIWarning, match="Leading whitespace"):
        list(Parser().parse("\n UNA:+.? '" + UNB_V4))


@pytest.mark.parametrize(
    "unb",
    [
        # 6-digit date in syntax 4, 8-digit date in syntax 3
        "UNB+UNOA:4+SENDER+RECIPIENT+240101:1200+REF1'",
        "UNB+UNOA:3+SENDER+RECIPIENT+20240101:1200+REF1'",
        # split date/time (AEK style) and missing time
        "UNB+UNOA:3+SENDER+RECIPIENT+240101+1200+REF1'",
        "UNB+UNOA:3+SENDER+RECIPIENT+240101+REF1'",
    ],
)
def test_unb_date_not_matching_syntax_version_raises(unb):
    """The UNB preparation date/time is strict, there is no accepted deviation."""
    with pytest.raises(EDISyntaxError, match="date/time of preparation"):
        Interchange.from_str(unb + "UNZ+0+REF1'")


def test_blank_release_character_in_syntax_4():
    """Syntax 4 forbids a space as release character: warn on read, refuse to write."""
    with pytest.warns(NonConformantEDIWarning, match="release character"):
        interchange = Interchange.from_str(
            "UNA:+. *'UNB+UNOA:4+SENDER+RECIPIENT+20240101:1200+REF1'"
            "IMD+F++:::STEEL BOLT M8'UNZ+1+REF1'"
        )
    assert interchange.segments[0].elements[2][3] == "STEEL BOLT M8"

    with pytest.raises(EDISyntaxError, match="release character"):
        interchange.serialize()

    interchange.characters.escape_character = "?"
    assert "STEEL BOLT M8" in interchange.serialize()


@pytest.mark.parametrize(
    "edi",
    [UNB_V4, UNB_V3, "UNA:+.? '" + UNB_V4, "UNA:+.  '" + UNB_V3],
)
def test_conformant_input_does_not_warn(edi):
    with warnings.catch_warnings():
        warnings.simplefilter("error", NonConformantEDIWarning)
        Interchange.from_str(edi)


def test_flag_suppresses_warnings():
    with warnings.catch_warnings():
        warnings.simplefilter("error", NonConformantEDIWarning)
        Interchange.from_file(f"{path}/sage_coala.ped", warn_non_conformant=False)
        Interchange.from_str(
            "\nUNA:+.? 'UNB+UNOA:4+SENDER+RECIPIENT+20240101:1200+REF1'UNZ+0+REF1'",
            warn_non_conformant=False,
        )


def test_parser_flag_takes_precedence():
    """A given parser's setting applies, not the from_str() argument."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", NonConformantEDIWarning)
        Interchange.from_file(
            f"{path}/sage_coala.ped", parser=Parser(warn_non_conformant=False)
        )
