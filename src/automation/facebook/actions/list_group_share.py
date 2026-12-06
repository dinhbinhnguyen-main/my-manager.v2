"""Facebook Buy/Sell Group Listing & Top-Group Cross-Sharing Action."""

import logging
from typing import List, Optional

from src.ai.gemini_service import GeminiService
from src.automation.base_automator import BaseAutomator
from src.db.repository import PostHistoryRepository
from src.automation.checkpoint_handler import CheckpointDetector, check_and_handle_identity_confirmation
from src.automation.facebook.ui import (
    check_and_click_buy_sell_tab,
    check_and_handle_gallery_retry,
    click_add_photos,
    click_next_button,
    click_publish_or_done,
    click_what_are_you_selling,
    collect_available_groups,
    dismiss_listing_tooltip_popups,
    fill_listing_details,
    filter_and_rank_groups_by_transaction_type,
    list_in_more_places,
    open_facebook_group,
    scroll_to_top_of_list,
    select_marketplace_checkbox,
    select_target_groups,
    wait_for_group_list,
)
from src.core.models import Account, AccountStatus
from src.db.repository import AccountRepository
from src.diagnostics.ui_dumper import dump_error_view, dump_step_view
from src.products import CRMProductService

logger = logging.getLogger(__name__)

__all__ = [
    "FBGroupShareAction",
    "check_and_click_buy_sell_tab",
    "check_and_handle_gallery_retry",
    "click_add_photos",
    "click_next_button",
    "click_publish_or_done",
    "click_what_are_you_selling",
    "collect_available_groups",
    "dismiss_listing_tooltip_popups",
    "dump_error_view",
    "dump_step_view",
    "fill_listing_details",
    "filter_and_rank_groups_by_transaction_type",
    "list_in_more_places",
    "open_facebook_group",
    "scroll_to_top_of_list",
    "select_marketplace_checkbox",
    "select_target_groups",
    "wait_for_group_list",
]


class FBGroupShareAction:
    def __init__(self, automator: BaseAutomator, account: Account):
        self.automator = automator
        self.account = account
        if hasattr(self.automator, "__dict__"):
            self.automator.account_uid = self.account.uid
        self.detector = CheckpointDetector(automator.device)
        self.v1_bridge = CRMProductService()
        self.ai_service = GeminiService()

    def execute_7step_group_share(
        self,
        group_id: str,
        title: str,
        price: str,
        description: str,
        image_paths: List[str],
        category: str = "Miscellaneous",
        condition: str = "New",
        location: str = "Da Lat",
        max_share_groups: int = 5,
        transaction_type: Optional[str] = None,
        property_id: Optional[str] = None,
        product_code: Optional[str] = None,
    ) -> bool:
        """Executes full 7-step Buy/Sell Group Listing & Top-Group Cross Sharing pipeline."""
        logger.info(f"Starting 7-Step Group Share pipeline for {self.account.uid} on Group '{group_id}'...")

        pushed_remotes = []
        current_step = "step_0_push_media"
        is_success = False
        try:
            if image_paths:
                pushed_remotes = self.automator.push_media(image_paths)

            current_step = "step_1_open_facebook_group"
            open_facebook_group(self.automator, group_id, timeout=15)

            is_cp, cp_msg = self.detector.is_checkpoint()
            if is_cp:
                current_step = "checkpoint_detected"
                AccountRepository.update_status(self.account.uid, AccountStatus.CHECKPOINT, cp_msg)
                return False

            current_step = "step_2_click_what_are_you_selling"
            click_what_are_you_selling(self.automator, timeout=20)

            if check_and_handle_identity_confirmation(self.automator, self.account.uid):
                self.automator.log("🚨 Account required Confirm Identity after clicking sell button. Aborting pipeline.")
                return False

            current_step = "step_3_click_add_photos"
            photo_count = min(len(image_paths), 5) if image_paths else 1
            click_add_photos(self.automator, photo_num=photo_count, timeout=15, max_retries=20)

            current_step = "step_4_fill_listing_details"
            fill_listing_details(
                self.automator,
                {
                    "title": title,
                    "price": price,
                    "category": category,
                    "condition": condition,
                    "location": location,
                    "description": description,
                },
                max_scroll_cycles=5,
            )

            current_step = "step_5_click_next_button"
            has_next = click_next_button(self.automator, timeout=15)

            if has_next:
                current_step = "step_6_list_in_more_places"
                trans_type = transaction_type or getattr(self.account, "transaction_type", "rental") or "rental"
                list_in_more_places(
                    self.automator,
                    share_groups_count=max_share_groups,
                    max_swipes=5,
                    transaction_type=trans_type,
                )

            current_step = "step_7_click_publish_or_done"
            click_publish_or_done(self.automator, timeout=20)

            try:
                PostHistoryRepository.record_post(
                    account_uid=self.account.uid,
                    property_id=str(property_id or "custom"),
                    product_code=product_code,
                    action_name="list_group_share",
                    target_group=str(group_id),
                    post_type="listing",
                    title=title,
                )
            except Exception as he:
                logger.warning(f"Failed to record post_history for {self.account.uid}: {he}")

            is_success = True
            logger.info(f"Successfully published 7-step Group Share listing for {self.account.uid}!")
            return True

        except Exception as e:
            logger.exception(f"Error during 7-Step Group Share execution at {current_step}: {e}")
            return False

        finally:
            if not is_success:
                logger.error(f"Execution failed at {current_step}. Dumping error view in finally block...")
                dump_error_view(self.automator, account_uid=self.account.uid, step_name=current_step)
            if pushed_remotes:
                self.automator.cleanup_media()

    def execute(
        self,
        group_ids: List[str],
        use_v1_product: bool = True,
        use_ai: bool = True,
        share_groups_count: int = 5,
        custom_content: Optional[str] = None,
    ) -> bool:
        """Executes 7-step Group Share with CRM Real Estate products and optional Gemini AI rewriting."""
        trans_type = getattr(self.account, "transaction_type", "rental") or "rental"

        if use_v1_product:
            product = self.v1_bridge.get_random_product_for_account(self.account)
            if not product:
                logger.error(f"No active product found for transaction_type '{trans_type}' in CRM DB.")
                return False

            raw_title, raw_desc = self.v1_bridge.format_product_summary(product)
            is_rental = str(product.get("transaction_type")) in ("rental", "1")

            if use_ai:
                ai_t, ai_d = self.ai_service.rewrite_real_estate_listing(
                    raw_title, raw_desc, is_rental=is_rental, account_uid=self.account.uid
                )
                t_clean = str(ai_t).strip() if ai_t else ""
                title = (
                    t_clean[:90].strip()
                    if t_clean and not t_clean.lower().startswith("```") and len(t_clean) >= 5
                    else (raw_title[:90].strip() or "BẤT ĐỘNG SẢN GIÁ TỐT")
                )
                d_clean = str(ai_d).strip() if ai_d else ""
                description = (
                    d_clean
                    if d_clean and not d_clean.lower().startswith("```") and len(d_clean) >= 10
                    else raw_desc
                )
            else:
                title = raw_title[:90].strip() or "BẤT ĐỘNG SẢN GIÁ TỐT"
                description = raw_desc

            images = self.v1_bridge.get_product_images(
                str(product.get("id")), account_uid=self.account.uid
            )[:5]
            raw_price = product.get("price", 1000000)
            unit = str(product.get("unit", "")).lower()
            try:
                p_val = float(raw_price)
                if "million_per_month" in unit or is_rental:
                    price = str(int(p_val * 1_000_000)) if p_val < 1000 else str(int(p_val))
                elif "billion" in unit or (0 < p_val < 1000):
                    price = str(int(p_val * 1_000_000_000))
                else:
                    price = str(int(p_val))
            except Exception:
                price = "1000000"
        else:
            title = "BẤT ĐỘNG SẢN GIÁ TỐT"
            description = custom_content or "Bài viết bất động sản chính chủ."
            images = []
            price = "1000000"

        first_group = group_ids[0] if group_ids else "muabannhadat"
        return self.execute_7step_group_share(
            group_id=first_group,
            title=title,
            price=price,
            description=description,
            image_paths=images,
            category="Miscellaneous",
            condition="New",
            location="Da Lat",
            max_share_groups=share_groups_count,
            transaction_type=trans_type,
            property_id=str(product.get("id")) if (use_v1_product and product) else None,
            product_code=(product.get("product_code") or product.get("pid")) if (use_v1_product and product) else None,
        )
