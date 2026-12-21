"""The automatic planner must show the reply behind each overlapping batch."""

import pytest

from tests.browser.test_returned_reply_handoff import review_replies


@pytest.mark.parametrize("width", [390, 1440])
def test_auto_compare_distinguishes_two_replies_with_the_same_status(
    logged_page, fdg_url, tmp_path, width
):
    review_replies(logged_page, fdg_url, tmp_path, width, automated=True)
