# User stories and their evidence

The situations QuotaMesh is built for, what has to be true in each, and what proves it. Tests are
in `tests/` and use made-up keys and stand-in services, except the two
[live tests](live-testing.md).

## Finding and knowing

| Situation | What has to be true | Proof |
| --- | --- | --- |
| "My keys are spread over many `.env` files" | Choosing a folder finds them, names each service and keeps every place. Templates and build folders are left out | `test_library.py`: `test_walk_finds_only_real_secret_files`, `test_scan_saves_each_key_once_with_every_place`; `test_recognize.py`: `test_secrets_are_attributed_to_their_service` |
| Root, frontend and backend `.env` in one repository | Shown as one project that lists each file | `test_files_are_grouped_into_projects` |
| The same key in five projects | One key with five places | `test_scan_saves_each_key_once_with_every_place` |
| "Which key is recharged, which is available?" | Each checkable key says Working, No credit, Rate limited or Rejected, and keeps being checked | `test_check.py`: `test_new_keys_are_checked_and_a_recharge_is_noticed`, `test_claude_credit_is_proven_with_one_token`, `test_balances_are_read_in_the_service_own_unit`; live: `test_a_real_key_checks_as_working` |
| "I loaded $20 on this key" | The amount counts down from tracked calls; a balance the service reports wins | `test_proxy.py`: `test_entered_credit_counts_down` |
| Serper, AWS, Stripe, databases, passwords | Found or saved, named, grouped, searchable and copyable; checked where the service allows it | `test_secrets_are_attributed_to_their_service`, `test_aws_keys_use_an_identity_call`, `test_passwords_credit_and_unknown_keys_can_be_managed` |
| A new key from anywhere | One box takes a key, a `NAME=value` line or a whole `.env` | `test_pasting_accepts_a_key_a_line_or_a_file` |

## Switching and owners

| Situation | What has to be true | Proof |
| --- | --- | --- |
| Several company Claude keys, recharged at random | An empty key is skipped and used again once it has credit | `test_an_empty_key_is_skipped_until_it_is_recharged` |
| Company and personal keys mixed | A key of another owner is never used | `test_a_key_of_another_owner_is_never_used` |
| Free Gemini keys from several Google accounts | One is used until its limit, then the next, and it returns after the reset | `test_many_free_gemini_keys_take_turns`, `test_rate_limits_move_on_and_come_back` |
| "Which project uses which key?" | Keys show every place; projects show the key in use | `test_scan_saves_each_key_once_with_every_place`; `test_library_api.py`: `test_adding_a_folder_fills_the_dashboard` |
| "Don't let one project spend it all" | A daily or monthly limit stops paid keys for that project | `test_a_project_spending_limit_stops_paid_keys` |

## Connecting

| Situation | What has to be true | Proof |
| --- | --- | --- |
| "Set it up once and leave my code alone" | Connect changes only the key and address lines; the official SDKs work unchanged | `test_wiring.py`: `test_connect_and_undo_give_back_the_identical_file`; `test_proxy.py`: `test_only_the_key_changes_on_the_way`; `scripts/integration_smoke.py` |
| "Does it really work with the real service?" | A connected project whose own key is refused is answered by the saved key | live: `test_a_connected_project_moves_to_the_real_key` |
| "Put it back" | Undo gives back the identical file and keeps later edits | `test_connect_and_undo_give_back_the_identical_file`, `test_edits_after_connecting_survive_undo` |
| A service that cannot be connected | One click writes a working key into its files | `test_replace_writes_the_working_key_everywhere` |

## Not losing or leaking anything

| Situation | What has to be true | Proof |
| --- | --- | --- |
| Upgrading from 0.2 | Saved keys are encrypted and no plain text is left; a failed upgrade changes nothing | `test_vault.py`: `test_v5_upgrade_encrypts_every_key_and_leaves_no_plain_text`, `test_failed_upgrade_leaves_the_v5_database_untouched` |
| The computer breaks | A recovery file brings keys and connected projects back | `test_recovery_unlocks_the_same_vault_and_rebuilds_a_new_one`, `test_recovery_brings_connected_projects_back` |
| Keys must stay private | Values are never printed or logged, and leave only through Reveal or Copy, to their own service | `test_cli_scan_and_list_never_print_values`, `test_nothing_private_is_recorded`, `test_values_leave_only_through_reveal_and_only_to_the_browser`, `test_a_key_is_only_ever_sent_to_its_own_service` |

## More than one device

| Situation | What has to be true | Proof |
| --- | --- | --- |
| A Windows laptop and a Mac | Both end up with every key, and the latest change wins | `test_both_computers_end_up_with_every_key`, `test_the_latest_change_wins_and_blanks_are_filled` |
| A key is removed on one | It goes from the other too, and a late computer does not bring it back | `test_removing_a_key_removes_it_from_the_other_computer_too`, `test_a_removed_key_that_a_late_computer_still_has_does_not_return` |
| No shared network | A share file works by AirDrop, Bluetooth or USB, and is useless without its passphrase | `test_the_share_file_needs_its_passphrase` |
| Somebody else on the network | Wrong codes, other certificates and unknown tokens get nothing | `test_devices.py` |
| Two new computers | Pressing a name and comparing six digits is enough, and nothing is saved before both confirm | `test_meet.py` |
| An iPhone without an app | A QR code opens a page once, for ten minutes, or until the phone is removed if it is kept | `test_phone.py` |

## The whole path

`scripts/browser_smoke.py` walks a new user through choosing a folder, saying who pays, using
another key, connecting, undoing, seeing a recharge and managing keys.
`scripts/release_smoke.py` does the command-line path with an installed package and real processes.
The manual version is the [testing guide](final-testing-guide.md).
