"""Shared Facebook UI interaction modules."""

from src.automation.facebook.ui.gallery_picker import (
    check_and_handle_gallery_retry,
    click_add_photos,
    dismiss_listing_tooltip_popups,
)
from src.automation.facebook.ui.group_navigator import (
    check_and_click_buy_sell_tab,
    click_what_are_you_selling,
    collect_available_groups,
    filter_and_rank_groups_by_transaction_type,
    list_in_more_places,
    open_facebook_group,
    scroll_to_top_of_list,
    select_marketplace_checkbox,
    select_target_groups,
    wait_for_group_list,
)
from src.automation.facebook.ui.listing_form import (
    click_next_button,
    click_publish_or_done,
    fill_listing_details,
)

__all__ = [
    "check_and_click_buy_sell_tab",
    "check_and_handle_gallery_retry",
    "click_add_photos",
    "click_next_button",
    "click_publish_or_done",
    "click_what_are_you_selling",
    "collect_available_groups",
    "dismiss_listing_tooltip_popups",
    "fill_listing_details",
    "filter_and_rank_groups_by_transaction_type",
    "list_in_more_places",
    "open_facebook_group",
    "scroll_to_top_of_list",
    "select_marketplace_checkbox",
    "select_target_groups",
    "wait_for_group_list",
]
