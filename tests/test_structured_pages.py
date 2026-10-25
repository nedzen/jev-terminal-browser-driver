"""A page whose body is one JSON value is a document, not an unrendered shell.

httpbin's form response is the whole body of the page: lines like
``"custname": "Jev Diag"``, no sentence, no prose. That is the same shape as a
shell that has not painted yet, so `page_is_shell` said the page was empty and the
drive that had just submitted the form reported blocked on its own success.
"""

from jev_driver.readiness import page_is_shell

# The shape httpbin /post returns: a dict, two levels deep, over 20 short lines.
POST_RESPONSE = (
    '{\n  "args": {}, \n  "data": "", \n  "files": {}, \n  "form": {\n'
    '    "custname": "Jev Diag"\n  }, \n  "headers": {\n    "Accept": "*/*"\n  },\n'
    '  "origin": "1.2.3.4", \n  "url": "https://httpbin.org/post"\n}'
)


def test_a_json_response_page_is_not_a_shell():
    """The submitted values are the document; there is nothing left to render."""
    assert page_is_shell(POST_RESPONSE) is False


def test_a_json_page_cut_by_the_text_cap_is_still_not_a_shell():
    """Page text is capped at 6000 chars, so a large response arrives mid-value and
    cannot be parsed: the line shape has to carry the verdict."""
    cut = POST_RESPONSE[: POST_RESPONSE.index('"origin"')] + '\n  "origin": "1.2.3.4", \n  "ur'
    assert page_is_shell(cut) is False
