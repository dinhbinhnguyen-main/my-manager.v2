"""Unit tests for FBCheckGroupLimitAction and group limit detection."""

import os
import unittest
from unittest.mock import MagicMock, patch

from src.core.models import Account, AccountStatus
from src.automation.base_automator import BaseAutomator
from src.automation.facebook.actions.check_group_limit import (
    FBCheckGroupLimitAction,
    GROUP_LIMIT_PATTERNS,
    GROUP_LIMIT_RAW_KEYWORDS,
)


class TestCheckGroupLimit(unittest.TestCase):
    def setUp(self):
        self.mock_device = MagicMock()
        self.mock_automator = MagicMock(spec=BaseAutomator)
        self.mock_automator.device = self.mock_device
        self.mock_automator.d = self.mock_device

        self.account = Account(
            uid="61599900011122",
            password="test_password",
            status=AccountStatus.LIVE,
            note="Initial live note",
        )
        self.action = FBCheckGroupLimitAction(self.mock_automator, self.account)

    def test_real_dump_limit_detection(self):
        """Tests that the real dump from 20261118_084919 triggers group limit detection."""
        dump_path = os.path.join(
            os.path.dirname(__file__), "dumps", "20261118_084919", "dumped_view.xml"
        )
        self.assertTrue(os.path.exists(dump_path), f"Dump XML not found at {dump_path}")

        with open(dump_path, "r", encoding="utf-8") as f:
            dump_content = f.read()

        # Simulate device dump_hierarchy returning the real dump XML
        self.mock_device.dump_hierarchy.return_value = dump_content

        # UI elements query returns False so it falls back to XML hierarchy matching
        default_elem = MagicMock()
        default_elem.exists = False
        self.mock_device.return_value = default_elem

        is_limited, reason = self.action.check_limit_screen()
        self.assertTrue(is_limited, "Expected group limit to be detected from real dump XML")
        self.assertTrue(
            any(kw in reason.lower() for kw in ["confirm your identity", "access groups", "unusual activity"]),
            f"Unexpected reason: {reason}",
        )

    def test_vietnamese_limit_detection(self):
        """Tests detection with Vietnamese restriction phrases."""
        vietnamese_xml = "<xml><node text='Xác nhận danh tính để truy cập nhóm' /></xml>"
        self.mock_device.dump_hierarchy.return_value = vietnamese_xml

        default_elem = MagicMock()
        default_elem.exists = False
        self.mock_device.return_value = default_elem

        is_limited, reason = self.action.check_limit_screen()
        self.assertTrue(is_limited)

    def test_element_regex_limit_detection(self):
        """Tests detection when a UI element directly matches regex patterns."""
        self.mock_device.dump_hierarchy.return_value = "<xml></xml>"

        def call_side_effect(**kwargs):
            elem = MagicMock()
            pattern = kwargs.get("textMatches", "") or kwargs.get("descriptionMatches", "")
            if "temporarily restricted" in pattern or "confirm your identity" in pattern:
                elem.exists = True
                elem.get_text.return_value = "You are temporarily restricted from posting to groups."
            else:
                elem.exists = False
            return elem

        self.mock_device.side_effect = call_side_effect

        is_limited, reason = self.action.check_limit_screen()
        self.assertTrue(is_limited)
        self.assertIn("temporarily restricted", reason.lower())

    @patch("src.automation.facebook.actions.check_group_limit.AccountRepository.update_status")
    def test_execute_limited_flow(self, mock_update_status):
        """Tests that when a limit is detected, DB is updated to AccountStatus.LIMITED with note='Confirm identify'."""
        self.mock_device.dump_hierarchy.return_value = "<xml><node text='Before you can access groups, we need to make sure you are really you.' /></xml>"
        default_elem = MagicMock()
        default_elem.exists = False
        self.mock_device.return_value = default_elem

        with patch.object(self.action.detector, "is_checkpoint", return_value=(False, "")):
            result = self.action.execute(group_id="5857815244230418", timeout=0)

            self.assertFalse(result)
            mock_update_status.assert_called_with(
                self.account.uid, AccountStatus.LIMITED, note="Confirm identify"
            )

    @patch("src.automation.facebook.actions.check_group_limit.AccountRepository.update_status")
    def test_execute_not_limited_flow(self, mock_update_status):
        """Tests clean group access flow where account is not limited."""
        self.mock_device.dump_hierarchy.return_value = "<xml><node text='Normal Group Feed' /></xml>"

        def call_side_effect(**kwargs):
            elem = MagicMock()
            pattern = kwargs.get("textMatches", "") or kwargs.get("descriptionMatches", "")
            # Simulate composer button exists
            if "Write something" in pattern:
                elem.exists = True
            else:
                elem.exists = False
            return elem

        self.mock_device.side_effect = call_side_effect

        # Set account status to IDLE so it updates to LIVE upon passing
        self.account.status = AccountStatus.IDLE

        with patch.object(self.action.detector, "is_checkpoint", return_value=(False, "")):
            result = self.action.execute(group_id="5857815244230418", timeout=0)

            self.assertTrue(result)
            mock_update_status.assert_called_with(
                self.account.uid, AccountStatus.LIVE, note="Group access OK"
            )


if __name__ == "__main__":
    unittest.main()
