# Pydifact - a python edifact library
#
# Copyright (c) 2017-2024 Christian González
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of
# this software and associated documentation files (the "Software"), to deal in
# the Software without restriction, including without limitation the rights to
# use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
import logging
import warnings
import xml.etree.ElementTree as ET  # nosec B405 - parses only bundled XML
from functools import lru_cache
from pathlib import Path
from typing import overload

from pydifact.constants import (
    EDI_DEFAULT_DIRECTORY,
    EDI_DEFAULT_SYNTAX,
    EDI_DEFAULT_VERSION,
    Element,
    M,
    service_segments,
)
from pydifact.exceptions import (
    EDISyntaxError,
    MissingImplementationWarning,
    NonConformantEDIWarning,
    ValidationError,
)
from pydifact.syntax.common import NUMERIC_RE, SegmentSchemaEntry
from pydifact.utils import get_syntax_release_version

logger = logging.getLogger(__name__)


@lru_cache(maxsize=32)
def _load_segments_xml(directory: str) -> ET.Element:
    """Load and cache segments.xml from the specified directory.

    Args:
        directory: The directory name under pydifact.syntax (e.g., 'd00a', 'd96a')

    Returns:
        The root element of the parsed XML tree

    Raises:
        ValueError: If `directory` points outside of pydifact.syntax
        FileNotFoundError: If segments.xml cannot be found in the directory
        ET.ParseError: If the XML file cannot be parsed
    """
    syntax_root = Path(__file__).parent / "syntax"
    data_path = (syntax_root / directory / "data").resolve()
    if not data_path.is_relative_to(syntax_root.resolve()):
        raise ValueError(
            f"Invalid directory '{directory}': must be a name below pydifact.syntax."
        )
    syntax_path = data_path / "segments.xml"

    if not syntax_path.exists():
        syntax_path = data_path / "simple_segments.xml"
        if not syntax_path.exists():
            raise FileNotFoundError(f"segments.xml not found in directory: {directory}")

    tree = ET.parse(syntax_path)  # nosec B314 - bundled package XML
    return tree.getroot()


class Segment:
    """Represents a low-level segment of an EDI interchange.

    This class is used internally. Real-world implementations of specialized should
    subclass Segment and provide
    the `tag` attribute and `validate()` method.
    """

    # tag is not a class attribute in this case, as each Segment instance could have another tag.
    __omitted__ = True
    # registry of typed segment subclasses, keyed by (tag, syntax version)
    plugins: dict[tuple[str, str], type["Segment"]] = {}
    schema: list[SegmentSchemaEntry] = []
    tag = ""
    # the EDIFACT syntax version this (typed) segment class applies to
    version: str = EDI_DEFAULT_VERSION
    elements: list[Element] = []

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if "__omitted__" not in cls.__dict__ or getattr(cls, "__omitted__") is False:
            cls.plugins[(cls.tag, str(cls.version))] = cls

    @overload
    def __init__(self, tag: str, /, *elements: Element): ...

    @overload
    def __init__(self, *elements: Element): ...

    def __init__(self, *args):
        """Create a new Segment instance.

        Params:
            tag: The code/tag of the segment. On Segment, must not be empty. On
                subclasses of Segment it can be omitted
            elements: The data elements for this segment, as (possibly empty) list.

        """
        # if there is no tag defined in the class itself, it MUST be passed as the first
        # argument.
        if not self.tag:
            if len(args) < 1:
                raise AttributeError(
                    f"{self}: A generic segment must provide a tag as first argument."
                )
            self.tag = args[0]

            self.elements = list(args[1:])
        else:
            self.elements = list(args)

        if not self.elements:
            warnings.warn(
                f"Segment {self.tag} is empty, and should be omitted completely.",
                category=NonConformantEDIWarning,
            )
        # Validate segment tag is uppercase alphanumeric 3‑letter string
        if (
            not isinstance(self.tag, str)
            or not self.tag.isalnum()
            or len(self.tag) != 3
            or not self.tag.isupper()
        ):
            raise ValueError(
                f"Segment tag must be an uppercase 3-letter string, not '{self.tag}'."
            )

    def __str__(self) -> str:
        """Returns the user-readable text representation of this segment."""
        return f"'{self.tag}' EDI segment: {self.elements}"

    def __repr__(self) -> str:
        return f"{self.tag} segment: {str(self.elements)}"

    def __eq__(self, other) -> bool:
        if isinstance(other, str):
            return str(self) == other
        # a typed segment (e.g. UNBSegment) equals a generic Segment with the
        # same tag and elements - in both directions.
        return (
            isinstance(other, Segment)
            and self.tag == other.tag
            and list(self.elements) == list(other.elements)
        )

    def __getitem__(self, key: int) -> Element | None:
        """
        Retrieves an element from the list of elements based on the provided index.

        If the index is out of bounds, the method returns `None`.
        """
        try:
            return self.elements[key]
        except IndexError:
            return None

    def __setitem__(self, key: int, value: Element) -> None:
        self.elements[key] = value

    def validate(self, syntax_version: str, directory: str) -> None:
        """
        Segment validation against a given syntax version and EDIFACT directory.

        The Segment class is part of the lower level interfaces of pydifact.
        Args:
            syntax_version: The EDIFACT syntax version to validate the segment against
                (e.g., "1", "300", "402", "40219"). The correct release will be
                determined automatically.
            directory: The directory name to validate the segment against
                (e.g., "d00a", "d96a"). Ignored for service segments, which are
                always validated against the service directory of the syntax
                release. If empty, no validation takes place.

        Raises:
            ValidationError, if the validation fails.
        """
        release_version = get_syntax_release_version(syntax_version)
        if self.tag in service_segments:
            # service segments are never part of a message directory, they are
            # defined per syntax release.
            directory = f"service/v{release_version}"

        if not directory:
            # no directory given to compare against
            return

        try:
            # load segments xml (or cache it)
            xml_root = _load_segments_xml(directory)

            if self.tag == "UNA":
                # UNA is special
                return

            # Find the segment definition in XML
            segment_def = xml_root.find(f".//segment[@id='{self.tag}']")

            if segment_def is None:
                logger.warning(f"No definition found for segment {self.tag}")
                raise ValidationError(
                    f"No definition found for segment "
                    f"{self.tag} in directory {directory}."
                )

            # Validate against XML schema
            # first get sub elements (data_element or composite_data_element)
            xml_elements = segment_def.findall("./*")
            # get count of required elements
            required_element_count = len(
                [
                    e
                    for e in xml_elements
                    if e.get("required", "false").lower() == "true"
                ]
            )

            # check if we have less than the required number of elements
            # defined in XML
            if len(self.elements) < required_element_count:
                raise ValidationError(
                    f"{self.tag}: Too few elements. Expected at least {required_element_count}, "
                    f"got {len(self.elements)}"
                )

            # check if we have more elements than defined in XML
            # the last one may be repeated, each repetition is an element of its own
            max_element_count = len(xml_elements)
            if xml_elements:
                max_element_count += int(xml_elements[-1].get("repeat", "1")) - 1
            if len(self.elements) > max_element_count:
                raise ValidationError(
                    f"{self.tag}: Too many elements. Expected {max_element_count}, "
                    f"got {len(self.elements)}: {self.elements}"
                )

            for index, xml_element in enumerate(xml_elements):
                element = self.elements[index] if index < len(self.elements) else None
                is_mandatory = xml_element.get("required", "false").lower() == "true"
                # repeat = int(xml_element.get("repeat", "1")) # not used yet

                if is_mandatory and element is None:
                    raise ValidationError(
                        f"{self.tag} Segment, pos. {index}: "
                        f"element {xml_element.get('id')} ({xml_element.get('name')}) "
                        f"is required."
                    )

                # An empty mandatory element is a content error, not a
                # structural one: the segment layout is intact, so the data is
                # still unambiguous. Accept it with a warning.
                if is_mandatory and element == "":
                    warnings.warn(
                        f"{self.tag} Segment, pos. {index}: "
                        f"mandatory element {xml_element.get('id')} "
                        f"({xml_element.get('name')}) is empty.",
                        category=NonConformantEDIWarning,
                        stacklevel=2,
                    )

                if element:
                    if xml_element.tag == "data_element":
                        if not isinstance(element, str):
                            raise ValidationError(
                                f"{self.tag} Segment, pos. {index}: "
                                f"element {xml_element.get('id')} ({xml_element.get('name')}) "
                                f"should be a simple data element, but got: "
                                f"{element}"
                            )
                        repeat = xml_element.get("repeat", "")
                        if not repeat.isdigit():
                            logger.warning(
                                "'repeat' attribute missing for "
                                f"element {directory}."
                                f"{xml_element.get('id')}"
                            )
                            repeat = "1"
                        # TODO: validate repeats

                        # validate data element (length, type)
                        # convert type and maxlength/minlength to repr string (e.g. "an..3")
                        type_code = xml_element.get("type")
                        length = int(xml_element.get("length", "0"))
                        maxlength = int(xml_element.get("maxlength", "0"))
                        value_length = len(element)
                        match type_code:
                            case "an":
                                # no validation necessary, all is allowed.

                                # this is dangerous, as supposedly many EDIFACT
                                # senders do not comply to standards and send all
                                # types of chars...

                                # for char in element:
                                #     if not char.isalnum():
                                #         raise ValidationError(
                                #             f"{self.tag} Segment, pos. {index}: "
                                #             f"element {xml_element.get('id')} ({xml_element.get('name')}) "
                                #             f"contains invalid character: {char}"
                                #         )
                                pass
                            case "n":
                                if not NUMERIC_RE.fullmatch(element):
                                    raise ValidationError(
                                        f"{self.tag} Segment, pos. {index}: "
                                        f"element {xml_element.get('id')} ({xml_element.get('name')}) "
                                        f"should be numeric, but got: "
                                        f"{element}"
                                    )
                                # sign and decimal mark do not count towards the length
                                value_length = sum(c.isdigit() for c in element)
                            case "a":
                                # Data element can include any letters, special
                                # characters, and control characters but no digits.
                                # Level A/B character sets include the space.
                                for char in element:
                                    if not (char.isalpha() or char == " "):
                                        raise ValidationError(
                                            f"{self.tag} Segment, pos. {index}: "
                                            f"element {xml_element.get('id')} ({xml_element.get('name')}) "
                                            f"contains invalid character: {char}"
                                        )

                        if maxlength:
                            if value_length > maxlength:
                                raise ValidationError(
                                    f"{self.tag} Segment, pos. {index}: "
                                    f"element {xml_element.get('id')} "
                                    f"({xml_element.get('name')}) "
                                    f"exceeds maximum length of {maxlength}: {element}"
                                )
                        elif length:
                            if value_length != length:
                                raise ValidationError(
                                    f"{self.tag} Segment, pos. {index}: "
                                    f"element {xml_element.get('id')} "
                                    f"({xml_element.get('name')}) "
                                    f"should be {length} characters long, but is "
                                    f"{value_length}: {element}"
                                )

        except FileNotFoundError:
            warnings.warn(
                f"segments.xml not found for directory '{directory}'. "
                f"Skipping XML-based validation for segment {self.tag}.",
                category=MissingImplementationWarning,
            )
        except ET.ParseError as e:
            warnings.warn(
                f"Failed to parse segments.xml: {e}. ",
                category=MissingImplementationWarning,
            )


class SegmentFactory:
    """Factory for producing segments."""

    @staticmethod
    def create_segment(
        name: str,
        *elements: Element,
        validate: bool = True,
        version: str = EDI_DEFAULT_VERSION,
        directory: str = EDI_DEFAULT_DIRECTORY,
    ) -> Segment:
        """Create a new instance of the relevant class type.

        Parameters:
            name: The name of the segment
            elements: The data elements for this segment
            validate: bool if True, the created segment is validated before return
            version: The version of the EDI standard this segment is based on
                    (default: 4)
            directory: The EDIFACT directory to validate against
        """
        # Basic segment type validation is done here.
        # The more special validation must be done in the corresponding Segment

        if not name:
            raise EDISyntaxError("The tag of a segment must not be empty.")

        if not isinstance(name, str):
            raise EDISyntaxError(
                f"The tag name of a segment must be a str, but is a {type(name)}: {name}"
            )
        if not name.isalnum():
            raise EDISyntaxError(
                f"Tag '{name}': A tag name must only contain alphanumeric characters."
            )
        plugin = Segment.plugins.get((name, str(version)))
        if plugin is not None:
            # use specific Segment subclass for this tag
            segment = plugin(*elements)
        else:
            # we don't support this kind of EDIFACT segment (yet), so
            # just create a generic Segment()
            segment = Segment(name, *elements)

        if validate:
            segment.validate(version, directory)

        return segment
