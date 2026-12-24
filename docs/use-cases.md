# Use cases

What people need from a place for all their keys, and what QuotaMesh does about each. Written on
24 December 2026 for version 0.4.0.

**Works** means that a test proves it. The tests are in `tests/` and use made-up keys and stand-in
services, so they show that QuotaMesh does the right thing with a reply, not that every service
still replies that way. **Partly** and **Not yet** say what is missing. The browser walk-through
(`scripts/browser_smoke.py`) goes through the pages like a person would.

## Finding keys by itself

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 1 | Find every key in all my projects without a list of them | Works | `test_walk_finds_only_real_secret_files` |
| 2 | Start with nothing to set up: the app looks in Desktop, Developer, Projects and similar | Works | `test_the_usual_folders_are_added_once` |
| 3 | Projects inside OneDrive's Desktop or Documents | Works | `test_folders_that_windows_keeps_in_onedrive_are_found` |
| 4 | Notice a key I add to a file, within seconds, in the background | Works | `test_the_watcher_notices_changed_files_and_tells_the_dashboard` |
| 5 | Notice a new project | Works | `test_the_background_loop_scans_at_start_and_survives_errors` (every ten minutes) |
| 6 | `.env`, `.env.local`, `.env.production`, `.envrc`, `.dev.vars` | Works | `test_walk_finds_only_real_secret_files` |
| 7 | A line I commented out still holds a real key | Works | `test_env_reader_handles_multiline_repeats_and_comments` |
| 8 | YAML, INI, TOML and `.properties` settings files | Works | `test_yaml_ini_and_properties` |
| 9 | JSON settings, also with comments | Works | `test_json_with_and_without_comments` |
| 10 | Google Cloud service account files, Firebase files | Works | `test_streamlit_and_service_account_files`, `test_settings_files_are_known_by_name` |
| 11 | Keys somebody wrote into code (Python, JavaScript, Swift, Go and others) | Works | `test_keys_written_into_code`, `test_keys_in_code_are_found_once_and_followed` |
| 12 | Keys in Jupyter notebooks | Works | `test_keys_in_a_notebook_keep_their_names` |
| 13 | AWS keys of the AWS command line | Works | `test_tool_files_are_read_only_after_permission` |
| 14 | Logins of npm, Docker, GitHub, Vercel, Netlify, Stripe, Hetzner, Kaggle, Hugging Face and more tools | Works | `test_every_tool_file_has_a_reader`, `test_files_of_single_tools` |
| 15 | Keys in my shell profile (`.zshrc`, `.bashrc`, PowerShell) | Works | `test_tool_files_are_read_only_after_permission` |
| 16 | Environment variables saved in Windows | Works | `test_windows_variables_are_shown_by_name` (with a stand-in for the registry) |
| 17 | Keys inside the settings of Claude Desktop, Cursor, VS Code and other MCP programs | Works | `test_settings_of_ai_programs_hold_keys_of_their_servers` |
| 18 | Ask me before looking at my tools' files | Works | `test_tool_files_are_asked_about_once` |
| 19 | Do not collect the sign-in of a Claude or ChatGPT subscription | Works | `test_tool_files_are_read_only_after_permission` |
| 20 | Do not save placeholders such as `your-key-here` | Works | `test_settings_placeholders_and_public_values_are_ignored` |
| 21 | Do not treat `PORT=3000` as a secret | Works | `test_ordinary_settings_are_not_ids` |
| 22 | Projects outside my user folder, such as `D:\work` | Works | Add the folder in Settings: `test_adding_a_folder_fills_the_dashboard` |
| 23 | Keys inside WSL or another drive, found without adding a folder | Not yet | Add the folder by hand |
| 24 | Keys only in old Git commits | Not yet | Only the files as they are now are read |

## Knowing what a key is

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 25 | Which service is this from? 355 services are known | Works | `test_more_services_are_recognised`, `test_every_format_has_a_start_or_a_reason` |
| 26 | AI keys: Claude, OpenAI, Gemini, Meta, Mistral, Groq, xAI and about 70 others | Works | `test_secrets_are_attributed_to_their_service` |
| 27 | Hosting keys: Vercel, Render, Netlify, Railway, Fly, Heroku, DigitalOcean, Hetzner | Works | `test_more_services_are_recognised` |
| 28 | AWS: both halves belong together | Works | `test_the_other_half_of_a_pair_is_found` |
| 29 | Google Cloud: API key, service account or project ID | Works | `test_more_services_are_recognised`, `test_ids_and_public_keys_are_found_but_are_no_secrets` |
| 30 | Vercel project ID and team ID | Works | `test_linked_folders_tell_their_project_and_team` |
| 31 | Other IDs: Render service, Cloudflare account and zone, Supabase and Firebase project, Azure tenant | Works | `test_ids_and_public_keys_are_found_but_are_no_secrets` |
| 32 | Public keys such as Stripe `pk_…`, kept apart from secrets | Works | `test_ids_are_saved_beside_the_keys_but_not_counted` |
| 33 | Is it a live key or a test key? | Works | `test_live_test_and_public_are_read_from_the_value_or_the_name` |
| 34 | A database address, with its password hidden | Works | `test_secrets_are_attributed_to_their_service` |
| 35 | A misleading name, such as `OPENAI_API_KEY` that is really for OpenRouter | Works | `test_a_neighbouring_address_corrects_a_misleading_name` |
| 36 | I pasted a key without a name | Works | `test_pasting_accepts_a_key_a_line_or_a_file` |
| 37 | A service QuotaMesh does not know | Works | It is saved as Unknown and you choose: `test_passwords_credit_and_unknown_keys_can_be_managed` |
| 38 | Private keys, wallet keys, webhook secrets, JWT secrets | Works | `test_secrets_without_a_fitting_check_are_only_saved` |
| 39 | Several keys of one service get names I can tell apart | Works | `test_labels_keep_what_the_variable_name_adds` |

## Whose account it is

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 40 | Which email or account does this key belong to? 59 services say so when the key is checked | Works | `test_the_account_comes_from_the_reply`, `test_a_check_records_the_account_and_the_end_date` |
| 41 | The AWS account number | Works | `test_aws_tells_its_account_number` |
| 42 | A comment beside the key says the email and password | Works | `test_a_comment_says_whose_key_it_is`, `test_the_comment_above_a_key_gives_its_account` |
| 43 | A line such as `CLOUDFLARE_EMAIL` names the account | Works | `test_an_email_variable_names_the_account` |
| 44 | I type the email and the password of the account myself | Works | `test_an_account_is_entered_and_its_password_never_shown` |
| 45 | Which account for Claude, OpenAI or Gemini? | Partly | Their API does not name the account, so it comes from a comment or from you |
| 46 | All keys of one email address together | Works | Keys, By account: browser walk-through |
| 47 | Passwords from Chrome, Edge, Firefox, 1Password, Bitwarden or LastPass | Works | `test_passwords_exported_from_a_browser_are_added_by_website`, `test_exports_of_other_password_managers_are_read` |
| 48 | The website of a password, one click away | Works | `test_passwords_exported_from_a_browser_are_added_by_website` |
| 49 | The same password on two websites | Works | `test_passwords_exported_from_a_browser_are_added_by_website` |
| 50 | One password shared by two logins stays two entries | Works | `test_two_logins_may_share_one_password` |
| 51 | Read passwords straight out of the browser | Not planned | Browsers protect them on purpose. Export them as CSV instead |
| 52 | Fill in passwords on websites | Not planned | Use Copy |

## Does it work, and is there credit?

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 53 | Test a key with one real request to its own service: 108 services | Works | `test_replies_become_plain_states`, `test_each_service_refuses_in_its_own_words` |
| 54 | Revoked or wrong key | Works | `test_each_service_refuses_in_its_own_words`; asked for real, see [the notes](live-provider-notes.md) |
| 55 | No credit left | Works | `test_an_empty_balance_means_no_credit`, `test_claude_credit_is_proven_with_one_token` |
| 56 | How much credit is left, when the service tells | Works | `test_balances_are_read_in_the_service_own_unit` |
| 57 | How much is left when the service does not tell | Works | Type what you loaded: `test_entered_credit_counts_down` |
| 58 | A recharged key comes back by itself | Works | `test_new_keys_are_checked_and_a_recharge_is_noticed` |
| 59 | Rate limited, and until when | Works | `test_rate_limits_move_on_and_come_back` |
| 60 | Expired, or expiring soon | Works | `test_end_dates_are_read_in_every_form`, `test_expiry_from_the_reply_a_header_or_a_second_request` |
| 61 | A token that carries its own end date (JWT) | Works | `test_a_token_that_carries_its_end_date_tells_it` |
| 62 | I know the end date and type it | Works | `test_email_password_tags_and_end_date_can_be_entered` |
| 63 | Tell me on the screen when a key stops working or is about to end | Works | `test_the_desktop_app_says_when_a_key_needs_its_owner`, `test_an_end_date_is_announced_once` (desktop apps) |
| 64 | Not accepted from my country | Works | `test_replies_become_plain_states` |
| 65 | A key of the EU region of a service | Works | `test_a_key_of_another_region_is_not_rejected` |
| 66 | A firewall page or an outage must not mark a good key as bad | Works | `test_a_firewall_page_is_not_an_answer`, `test_network_trouble_and_odd_replies_change_nothing` |
| 67 | A key is only ever sent to its own service | Works | `test_a_key_is_only_ever_sent_to_its_own_service`, `test_a_key_never_goes_to_an_address_made_from_untrusted_text` |
| 68 | Checking costs nothing, or next to nothing | Works | One token for Claude and OpenAI, which can be turned off: `test_switching_checks_off_is_respected` |
| 69 | Check everything at once | Works | **Check all**: browser walk-through |
| 70 | Test Serper, database passwords and SMTP logins | Not yet | No check that could be confirmed as harmless. They are saved and named |

## Keeping order

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 71 | Mark keys as Public, Office, Personal, Client or any word | Works | `test_email_password_tags_and_end_date_can_be_entered` |
| 72 | Mark twenty keys at once | Works | `test_several_keys_are_changed_together`, `test_several_keys_at_once` |
| 73 | Who pays for it | Works | `test_owners_flow_from_projects_to_their_keys` |
| 74 | Which projects use this key? | Works | `test_scan_saves_each_key_once_with_every_place` |
| 75 | Which keys does this project need? | Works | `test_adding_a_folder_fills_the_dashboard` |
| 76 | On which computer is it used? | Works | `test_keys_places_and_env_files_reach_the_other_device` |
| 77 | Group by type, project, account, owner, tag or device | Works | Browser walk-through |
| 78 | Search by anything: service, project, email, tag, website | Works | Browser walk-through |
| 79 | A note on a key | Works | `test_keys_can_be_edited_and_removed` |
| 80 | A key I removed does not come back with the next scan | Works | `test_removed_keys_stay_removed_until_added_by_hand` |
| 81 | A key that left its file is kept | Works | `test_changed_and_removed_files_are_followed` |
| 82 | Make a new random secret | Works | **Make one** in Add: browser walk-through |

## Using keys

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 83 | Copy a key without seeing it | Works | `test_copy_uses_the_native_clipboard_and_never_returns_the_value` |
| 84 | Copy several keys as lines for a new `.env` file | Works | `test_saved_keys_become_env_lines_that_read_back` |
| 85 | I deleted a `.env` file by accident | Works | `test_a_missing_env_file_is_put_back_and_never_overwritten` |
| 86 | What did this `.env` file say last week? | Works | The last ten versions: `test_env_files_are_kept_encrypted_with_their_versions` |
| 87 | I deleted the project and cloned it again | Works | `test_the_env_file_of_a_deleted_project_comes_back_in_a_new_folder` |
| 88 | Replace a dead key in every file that has it | Works | `test_replace_writes_the_working_key_everywhere` |
| 89 | My app moves to another key by itself when one is empty | Works | `test_an_empty_key_is_skipped_until_it_is_recharged` |
| 90 | Never spend the company's key on my own project | Works | `test_a_key_of_another_owner_is_never_used` |
| 91 | A daily or monthly spending limit for a project | Works | `test_a_project_spending_limit_stops_paid_keys` |
| 92 | Undo everything QuotaMesh changed in a file | Works | `test_connect_and_undo_give_back_the_identical_file` |
| 93 | Put back the file of a connected project | Works | It gets its real keys and stops saying "Connected": `test_the_copy_of_a_connected_file_has_the_real_lines` |
| 94 | Write keys into Vercel, Render or GitHub settings | Not yet | Copy as `.env` and paste it there |

## More than one computer

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 95 | The same keys on my Windows PC and my Mac | Works | `test_the_latest_change_wins_and_new_keys_flow_both_ways`; two real programs were run against one folder |
| 96 | Through what I already have: OneDrive, iCloud Drive, Dropbox, Google Drive, a USB stick | Partly | `test_folders_of_sync_services_are_suggested`. Tried with ordinary folders, not with each cloud drive |
| 97 | Nobody who opens that folder can read the keys | Works | `test_a_wrong_code_or_no_code_joins_nothing`, `test_the_folder_key_and_code_are_sealed_in_the_database` |
| 98 | See what is on the other computer, per project | Works | `test_keys_places_and_env_files_reach_the_other_device` |
| 99 | Create the `.env` file of a project on the second computer | Works | `test_an_env_file_is_created_on_the_other_device` |
| 100 | A password changed on one computer changes on the other | Works | `test_a_changed_password_replaces_the_old_one_everywhere` |
| 101 | A key removed on one computer goes on the other, unless a project there uses it | Works | `test_a_removed_key_goes_everywhere_unless_a_project_still_has_it` |
| 102 | The cloud drive is offline or still copying | Works | `test_an_unreachable_folder_loses_nothing`, `test_a_half_copied_or_foreign_file_is_skipped` |
| 103 | Take one computer out again | Works | `test_stopping_takes_this_device_out` |
| 104 | Give a colleague two keys, once, by chat or email | Works | `test_chosen_keys_are_shared_as_one_text_and_a_code` |
| 105 | Keys on my phone | Not planned | QuotaMesh is a Windows and Mac program |

## Not losing or leaking anything

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 106 | Everything is encrypted on the disk | Works | `test_sealed_values_are_bound_to_their_row_and_key` |
| 107 | The computer breaks | Works | `test_the_recovery_file_brings_back_accounts_tags_and_env_files` |
| 108 | A key is written in code | Works | Home, "Worth making safer": `test_keys_in_code_are_found_once_and_followed` |
| 109 | A `.env` file is in Git by mistake | Works | `test_files_in_git_are_marked` |
| 110 | A secret key is sent to every visitor's browser (`NEXT_PUBLIC_…`, `VITE_…`) | Works | Home, "Worth making safer": browser walk-through |
| 111 | Keys never appear in logs or on the command line | Works | `test_nothing_private_is_recorded`, `test_cli_scan_and_list_never_print_values` |
| 112 | Another website open in my browser cannot read them | Works | `test_every_route_needs_a_session`, `test_values_leave_only_through_the_signed_in_browser` |
| 113 | Upgrading keeps everything I saved | Works | `test_v6_database_learns_accounts_tags_and_end_dates` |

## Where the list of services comes from

Each service in `src/quotamesh/registry/services.toml` has the pattern of its keys, the usual names
of its variables, or both. Each check names the page of the service's documentation it follows and
the date it was read. All 108 checks were asked once with a made-up key on 24 December 2026: 101
gave the expected refusal. The other seven are explained in
[the notes](live-provider-notes.md). What a check does with a **valid** key rests on the
documentation, except for OpenAI and Gemini, which were tried with real keys.
