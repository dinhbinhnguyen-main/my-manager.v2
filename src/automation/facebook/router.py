import time
import logging
from typing import Dict, Any, List, Optional

from src.core.models import Account
from src.automation.base_automator import BaseAutomator
from src.automation.facebook.login import FBLoginAction
from src.automation.facebook.warmup import FBWarmupAction
from src.automation.facebook.marketplace import FBMarketplaceAction
from src.automation.facebook.actions.discussion_group import FBDiscussionGroupAction
from src.automation.facebook.actions.post_group import FBPostGroupAction
from src.automation.facebook.actions.join_group import FBJoinGroupAction
from src.automation.facebook.actions.list_group_share import FBGroupShareAction
from src.automation.facebook.actions.list_marketplace_share import FBMarketplaceShareAction
from src.automation.facebook.actions.single_listing import FBSingleListingAction
from src.automation.facebook.actions.scroll_feed import FBScrollFeedAction
from src.automation.facebook.actions.reel_interactions import FBReelInteractionsAction
from src.automation.facebook.actions.open_facebook_scrcpy import FBOpenFacebookScrcpyAction
from src.automation.facebook.actions.check_group_limit import FBCheckGroupLimitAction

logger = logging.getLogger(__name__)


class FBActionRouter:
    """Dispatches requested Facebook actions to their respective handlers."""

    @staticmethod
    def dispatch(
        automator: BaseAutomator,
        account: Account,
        action_name: Optional[str],
        params: Optional[Dict[str, Any]] = None
    ) -> bool:
        params = params or {}
        if not action_name:
            logger.error(f"Cannot dispatch Facebook action: action_name is None or empty for account UID {account.uid}")
            return False
        action = str(action_name).lower().strip()
        logger.info(f"Routing Facebook action '{action}' for account UID {account.uid}...")

        if action in ["login", "fb_login"]:
            act = FBLoginAction(automator, account)
            return act.execute(
                deeplink=params.get("deeplink", "fb://feed"),
                apk_path=params.get("apk_path")
            )

        elif action in ["warmup", "scroll", "scroll_feed", "fb_scroll_feed"]:
            act = FBScrollFeedAction(automator, account)
            return act.execute(
                max_swipes=params.get("max_swipes", params.get("scroll_count", 20)),
                min_delay=params.get("min_delay", 3.0),
                max_delay=params.get("max_delay", 8.0),
                max_likes=params.get("max_likes", 0)
            )

        elif action in ["marketplace", "marketplace_post", "fb_marketplace"]:
            act = FBMarketplaceAction(automator, account)
            return act.execute_v1_real_estate_post(
                transaction_type=params.get("transaction_type", "sale"),
                use_ai=params.get("use_ai", True)
            )

        elif action in ["list_marketplace_share", "marketplace_share", "fb_list_marketplace_share", "fb_marketplace_share"]:
            act = FBMarketplaceShareAction(automator, account)
            return act.execute(
                use_v1_product=params.get("use_v1_product", True),
                use_ai=params.get("use_ai", True),
                transaction_type=params.get("transaction_type", "sale"),
                share_groups_count=int(params.get("share_groups_count", params.get("max_share_groups", 20))),
                custom_content=params.get("custom_content", params.get("content")),
                image_paths=params.get("image_paths", []),
                location=params.get("location", "Da Lat")
            )

        elif action in ["single_listing", "fb_single_listing", "post_single_group"]:
            act = FBSingleListingAction(automator, account)
            return act.execute(
                group_count=int(params.get("group_count", params.get("target_groups_count", 3))),
                use_v1_product=params.get("use_v1_product", True),
                use_ai=params.get("use_ai", True),
                transaction_type=params.get("transaction_type"),
                custom_content=params.get("custom_content", params.get("content")),
                image_paths=params.get("image_paths", []),
                property_id=params.get("property_id", params.get("product_id"))
            )

        elif action in ["post_group", "fb_post_group"]:
            group_id = params.get("group_id")
            if not group_id:
                logger.error("Missing required parameter 'group_id' for post_group action.")
                return False

            content = params.get("content", "Real estate share post.")
            images = params.get("image_paths", [])
            act = FBPostGroupAction(automator, account)
            return act.execute(group_id=str(group_id), content=content, image_paths=images)

        elif action in ["join_group", "fb_join_group"]:
            keyword = params.get("keyword")
            group_id = params.get("group_id")
            group_count = int(params.get("group_count", 3))

            if not keyword and not group_id:
                logger.error("Missing required parameter 'keyword' or 'group_id' for join_group action.")
                return False

            act = FBJoinGroupAction(automator, account)
            return act.execute(keyword=keyword, group_count=group_count, group_id=str(group_id) if group_id else None)

        elif action in ["group_share", "list_group_share", "fb_list_group_share"]:
            group_ids = params.get("group_ids", [])
            if not group_ids and "group_id" in params:
                group_ids = [params["group_id"]]

            if not group_ids:
                logger.error("Missing required parameter 'group_ids' for group_share action.")
                return False

            share_groups_count = int(params.get("share_groups_count", params.get("max_share_groups", 20)))

            act = FBGroupShareAction(automator, account)
            return act.execute(
                group_ids=[str(g) for g in group_ids],
                use_v1_product=params.get("use_v1_product", True),
                use_ai=params.get("use_ai", True),
                share_groups_count=share_groups_count,
                custom_content=params.get("custom_content")
            )

        elif action in ["discussion_group", "fb_discussion_group", "discussion", "post_discussion_group"]:
            act = FBDiscussionGroupAction(automator, account)
            return act.execute(
                use_v1_product=params.get("use_v1_product", True),
                use_ai=params.get("use_ai", True),
                group_id=params.get("group_id"),
                custom_content=params.get("custom_content", params.get("content")),
                image_paths=params.get("image_paths", []),
                transaction_type=params.get("transaction_type")
            )

        elif action in ["reel_interactions", "fb_reel_interactions", "reel", "fb_reel", "reels"]:
            reel_id = params.get("reel_id")
            if not reel_id:
                logger.error("Missing required parameter 'reel_id' for reel_interactions action.")
                return False

            act = FBReelInteractionsAction(automator, account)
            return act.execute(
                reel_id=str(reel_id),
                like=params.get("like", True),
                comment=params.get("comment", False),
                comment_content=params.get("comment_content", ""),
                share=params.get("share", False),
                share_num=int(params.get("share_num", 1)),
                save=params.get("save", False),
                watch_delay=float(params.get("watch_delay", 15.0)),
            )

        elif action in [
            "open_facebook_scrcpy",
            "open_scrcpy",
            "open_facebook",
            "open_app",
            "view_account",
            "fb_scrcpy",
            "fb_open_scrcpy",
        ]:
            act = FBOpenFacebookScrcpyAction(automator, account)
            return act.execute(
                deeplink=params.get("deeplink", "fb://feed"),
                wait_for_close=params.get("wait_for_close", True),
                package_name=params.get("package_name", "com.facebook.katana"),
            )

        elif action in ["check_group_limit", "check_limit", "group_limit", "fb_check_limit"]:
            act = FBCheckGroupLimitAction(automator, account)
            return act.execute(
                group_id=params.get("group_id"),
                timeout=int(params.get("timeout", 15)),
            )

        elif action in ["check_login", "is_logged_in"]:
            from src.core.models import AccountStatus
            from src.db.repository import AccountRepository
            from src.automation.facebook.login import record_login_result

            deeplink = params.get("deeplink", "fb://feed")
            app_started = automator.open_facebook_app(deeplink=deeplink, max_attempts=4)
            if not app_started:
                logger.error(f"Failed to start Facebook app for UID {account.uid} after retries.")
                is_logged = False
                status_msg = "APP_NOT_RUNNING: Could not launch Facebook app ('com.facebook.katana')"
                db_status = AccountStatus.ERROR
            else:
                # After launching Facebook app, wait 10s for app to load completely before checking
                wait_seconds = float(params.get("wait_after_launch", params.get("wait_time", 10.0)))
                logger.info(f"Facebook app launched for UID {account.uid}. Waiting {wait_seconds:.0f}s for app to finish loading...")
                time.sleep(wait_seconds)
                automator.handle_system_popups()

                is_logged, status_msg = automator.check_is_logged_in()
                if is_logged:
                    logger.info(f"Account UID {account.uid}: {status_msg}")
                    db_status = AccountStatus.LIVE
                elif "CHECKPOINT" in status_msg:
                    logger.warning(f"Account UID {account.uid}: {status_msg}")
                    db_status = AccountStatus.CHECKPOINT
                else:
                    logger.warning(f"Account UID {account.uid}: {status_msg}")
                    db_status = AccountStatus.IDLE

            try:
                AccountRepository.update_status(account.uid, db_status, note=status_msg)
            except Exception as dbe:
                logger.error(f"Failed to update account {account.uid} status in DB: {dbe}")

            try:
                record_login_result(
                    uid=account.uid,
                    success=is_logged,
                    status=db_status,
                    message=status_msg,
                )
            except Exception as lge:
                logger.error(f"Failed to record check_login result in log files: {lge}")

            return is_logged

        else:
            logger.error(f"Unsupported Facebook action '{action_name}'.")
            return False


def execute_action(action_name: Optional[str], adb_port: int, params: Dict[str, Any]) -> Dict[str, Any]:
    """Top-level action execution dispatcher used by JobRunner."""
    from src.db.repository import AccountRepository

    if not action_name:
        return {"status": "failed", "message": "Action name is required and cannot be None or empty."}

    account_uid = params.get("account_uid", "")
    account = AccountRepository.get_by_uid(account_uid)
    if not account:
        # Create a transient Account instance if not found in DB
        account = Account(uid=account_uid, password="", username="")

    automator = BaseAutomator(adb_port=adb_port)
    try:
        if not automator.initialize():
            return {"status": "failed", "message": f"Failed to initialize ADB/UIAutomator2 on port {adb_port}"}
        ok = FBActionRouter.dispatch(automator, account, action_name, params)
        if ok:
            return {"status": "success", "message": f"Action '{action_name}' completed successfully"}
        else:
            return {"status": "failed", "message": f"Action '{action_name}' returned failure"}
    except Exception as e:
        logger.exception(f"Exception executing action '{action_name}': {e}")
        return {"status": "failed", "message": str(e)}
    finally:
        automator.close()
