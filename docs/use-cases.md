# Use cases

What people need from a place for all their keys, and what QuotaMesh does about each. Written on
24 December 2026, first for version 0.4.0; 114 to 157 came with 0.5.0.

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
| 45 | Which account for Claude, OpenAI or Gemini? | Partly | Claude and OpenAI name only the ID of the organisation (see 147), Gemini nothing. The email comes from a comment or from you |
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
| 94 | Write keys into Vercel, Render or GitHub settings | Not planned | QuotaMesh says which of them have the key. Copy as `.env` and paste it there |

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

## Keeping a project complete

Added in 0.5.0 after reading what developers report: see [what people told](#what-people-told).

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 114 | I pulled new code and the app breaks, because a colleague added a variable | Works | `test_variables_that_the_example_added_are_noticed_without_reading_code` [1] |
| 115 | Fill the missing variables from keys I already have | Works | `test_a_missing_key_is_added_and_the_rest_stays_byte_for_byte` |
| 116 | A fresh clone has only `.env.example` | Works | `test_a_clone_with_only_an_example_is_filled_from_saved_keys` |
| 117 | A new Git worktree has no `.env` files | Works | `test_a_new_worktree_gets_the_files_of_the_other_copy` [2] |
| 118 | Which variables does the code need that no file has? | Works | `test_the_code_tells_which_variables_it_needs`. Names put together at run time are not seen |
| 119 | Which variables are not used any more? | Works | `test_variables_that_nothing_mentions_are_listed_with_care` |
| 120 | Make a `.env.example` for my team, with names only | Works | `test_an_example_file_is_made_and_extended_without_values` |
| 121 | A program or an AI agent overwrote my `.env` and the keys are gone | Works | `test_lines_that_an_overwritten_file_lost_are_reported_and_come_back` [3] |
| 122 | The key is right but does not work: a hidden space, curly quotes, an open quote | Works | `test_values_that_would_not_work_are_repaired_in_place` [4] |
| 123 | I changed the file, but the app uses another key: a variable of the shell or of Windows wins | Works | `test_a_variable_of_the_whole_computer_wins_over_the_file` [5] |
| 124 | It works here but not in production: what differs? | Works | Names only: `test_files_are_compared_by_name_only` |
| 125 | A live key in my test settings, or the other way round | Works | `test_live_and_test_keys_in_the_wrong_file` [6] |
| 126 | The next `git add` would take my `.env` along | Works | `test_a_file_that_git_would_take_along_is_noticed_and_kept_out` |
| 127 | `docker build` copies my `.env` into the image | Works | `test_files_that_docker_copies_into_the_image` [7] |
| 128 | A certificate in the project is about to end | Works | `test_certificates_tell_when_they_end` |
| 129 | The model my app uses will be switched off | Partly | OpenAI's models that end on 14 January 2027. Other services are not listed yet |
| 130 | Check a project before a commit, or in a script | Works | `quotamesh check`: `tests/test_review.py` |
| 131 | Start an app with its keys without a `.env` file on the disk | Works | `quotamesh run`: `tests/test_launch.py` [8] |

## When a key must change

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 132 | A key leaked. What do I do, in which order? | Works | **It leaked** in the key's panel: new key, files, other places, then delete the old one. Browser walk-through [9] |
| 133 | Put a new key into every file at once | Works | `test_a_new_key_takes_over_everywhere_and_the_old_one_is_retired` |
| 134 | I copied the new key wrong | Works | It is checked before a file changes: `test_a_new_key_is_checked_and_takes_over` |
| 135 | Where else must I change it? | Works | Other devices, Vercel, Netlify, GitHub Actions and others, told by the project's own files: `test_where_a_project_runs_besides_here` [10] |
| 136 | I replaced the key. Is the old one really off? | Works | It keeps being tested, and Home says so until the service refuses it [11] |
| 137 | A hosting service was broken into. Which keys were there? | Works | Keys, "Deployed on": browser walk-through [12] |
| 138 | An old key of a forgotten project still works and can cost money | Works | Keys, "Not used": browser walk-through [13] |
| 139 | Remind me to change a key on a day I choose | Works | `test_dates_ways_to_sign_in_and_whom_a_key_was_given` |
| 140 | Somebody leaves the team. Which keys did I give them? | Works | Same test. QuotaMesh knows only what was shared through it, with a name |
| 141 | The service switches off this kind of key | Partly | Supabase's older keys: `test_notes_on_powerful_and_ending_keys` |
| 142 | This key can do far more than I need | Partly | Live Stripe keys, classic GitHub tokens and Claude admin keys: same test |

## Credit, once more

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 143 | My paid credit ends by date and nobody tells me | Works | Type or click the day; Home warns 30 days before [14] |
| 144 | Warn me before it is empty | Works | Below a tenth, or below one dollar: browser walk-through |
| 145 | I have paid, and it still says no credit | Works | `test_after_paying_the_key_is_looked_at_often` [15] |
| 146 | Take me to the page where I add credit or set a limit | Works | `test_pages_for_keys_and_credit_are_dated_and_complete`. Limits for six services |
| 147 | Which Claude or OpenAI account is this key from? | Works | Both name the organisation by its ID. Type the email once and it holds for all its keys: `test_claude_and_openai_name_the_organization`, `test_an_account_named_at_one_key_holds_for_its_organization` |
| 148 | How much money is left altogether? | Works | Home, when at least one service reports dollars |

## Copies, lists and people

| # | Use case | State | Proof or limit |
| --- | --- | --- | --- |
| 149 | Did my AI assistant write my keys into its own files? | Works | Claude Code, Codex, Cursor, Copilot, Cline and others, and twelve shells and consoles. Settings, "Look for copies": `test_copies_are_found_where_tools_and_shells_keep_them`. Cursor's largest file is often too large and is then named as not read |
| 150 | Is one of my keys in an old commit? | Works | In the check-up: browser walk-through and `tests/test_leftovers.py` |
| 151 | End dates in my own calendar, also when QuotaMesh is closed | Works | `test_end_dates_reach_the_calendar`, `test_a_second_import_updates_the_same_entries` |
| 152 | A list for a client or a successor: what exists, whose account, no secrets | Works | `test_a_project_list_says_everything_but_the_secrets`, `test_an_owner_list_holds_what_they_pay_and_what_their_projects_use` |
| 153 | Take everything with me to another password manager | Works | A CSV file that opens after a clear yes: `test_everything_leaves_and_comes_back_unchanged` |
| 154 | Bring my passwords from a browser or another manager | Works | `test_exports_are_taken_over`. Codes and cards are left out: `test_codes_and_cards_in_notes_are_never_saved` |
| 155 | Did I sign in with Google, GitHub or a password? | Works | `test_dates_ways_to_sign_in_and_whom_a_key_was_given` [16] |
| 156 | I share my screen, or copied a key and forgot it | Works | A shown key hides itself, and the desktop apps empty the clipboard, both after a minute |
| 157 | This warning is fine for me, do not show it again | Works | `test_a_notice_is_hidden_and_shown_again`. It returns when its cause changes [17] |

## What people told

Read on 24 December 2026. The notes behind the table are first-hand reports where possible. Numbers from
companies that sell security products are marked, and `*` means that only the text shown by a web search
was read, not the page. Reddit does not allow automated reading and is missing,
so freelancers and agencies are under-represented.

1. An example file that is out of date: [Tighten](https://tighten.com/insights/dot-env-files-the-silent-killer)\*,
   [dotenv-diff](https://news.ycombinator.com/item?id=46209361).
2. [Worktrees without `.env`](https://spin.atomicobject.com/git-worktrees-untracked-files)\*.
3. [An agent's `git reset` took the secrets](https://aident.ai/blog/stop-claude-code-git-reset-deleting-env-secrets)\*.
4. [A new line at the end broke the sign-in](https://dev.to/nareshipme/how-trailing-newlines-in-environment-variables-silently-broke-our-s3-auth-5cc4)\*.
5. A forgotten `ANTHROPIC_API_KEY` in the shell billed people who have a subscription:
   [$152 in two days](https://github.com/anthropics/claude-code/issues/39903),
   [an expensive lesson](https://github.com/anthropics/claude-code/issues/12352).
6. [Test runs in a live Stripe account](https://dev.to/lawebe/we-leaked-1368-customers-into-our-live-stripe-account-via-e2e-tests-58kk)\*.
7. [10,456 images with keys](https://flare.io/learn/resources/docker-hub-secrets-exposed) (a company's count),
   [one person's own search](https://incoherency.co.uk/blog/stories/secrets-on-dockerhub.html).
8. Asked for as [a local `op run`](https://news.ycombinator.com/item?id=30859016). A delay before each start
   [was a reason to leave](https://news.ycombinator.com/item?id=34967354).
9. GitHub's order: [replace, then switch off, then look for misuse](https://docs.github.com/en/code-security/tutorials/remediate-leaked-secrets/remediating-a-leaked-secret).
10. [One leaked key, 13 copies](https://securityboulevard.com/2026/11/why-is-credential-rotation-so-hard-follow-one-leaked-production-key)\*.
11. [Deleted keys that still worked](https://community.openai.com/t/api-key-deleted-but-still-usable/995249).
    64 % of keys that were valid in 2022 still worked in 2026 ([GitGuardian](https://blog.gitguardian.com/the-state-of-secrets-sprawl-2026/), a company's count).
12. Railway, October 2026: ["I have to rotate all my keys instead of eating dinner with my kids"](https://news.ycombinator.com/item?id=50188862).
13. [A key of 2018 cost about $19,000](https://discuss.ai.google.dev/t/stuck-for-60-days-with-19-000-bill-due-to-gemini-privilege-escalation-on-a-legacy-2018-maps-key-case-id-72347951/179135)
    (credited back later).
14. ["Paid credits expired wth?"](https://community.openai.com/t/paid-credits-expired-wth/1041718), 11,600 views;
    [the same for Claude](https://news.ycombinator.com/item?id=44793446), 272 points.
15. [App offline for up to 30 minutes after paying](https://community.openai.com/t/can-you-please-fix-your-caching-on-the-quota-for-the-api-requests/1384805).
16. [The Bitwarden request](https://community.bitwarden.com/t/social-third-party-login/13064) has been open since 2020, with 53 votes.
17. ["The cost of false positives is ignoring it completely"](https://news.ycombinator.com/item?id=27761914).

## What it deliberately does not do

Ideas that were looked at and left out, because people who tried them were unhappy or because they
would make QuotaMesh harder to understand.

| Idea | Why not |
| --- | --- |
| Change or delete keys at the services by itself | It can stop a running website. QuotaMesh opens the page and checks the result ([one voice](https://news.ycombinator.com/item?id=47797489)) |
| Nag about every key that is older than 90 days | Warnings without a reason get ignored. A reminder is there for the keys you choose |
| A security score, or a warning for everything | People [turn such tools off](https://news.ycombinator.com/item?id=47094192) |
| An alarm for public keys | They are made to be public ([Supabase](https://news.ycombinator.com/item?id=46662305)) |
| Rewrite the Git history | GitHub says it is generally not needed once the key is off, and names [eight side effects](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository) |
| Ask other companies whether a key leaked | Parts of your keys would leave the computer |
| Promise to stop AI agents or malware from reading keys | Nothing that runs under your own user can. **Connect** at least leaves only a stand-in in the file |
| Encrypted `.env` files in Git | [Merge conflicts](https://github.com/getsops/sops/issues/52) and one more key to lose |
| A cloud account, teams, roles | The reason many people do not use the existing tools |
| Write into Vercel, GitHub and other services | Every service needs its own powerful token. QuotaMesh says where to paste |
| A password prompt at every start | ["Would get old quickly"](https://news.ycombinator.com/item?id=47135921) |
| Several free accounts to get more quota | It breaks the rules of the services |
| Track subscriptions, bank accounts or the mailbox | ["Holy privacy intrusion"](https://news.ycombinator.com/item?id=10771594) |
| Codes for two-factor sign-in | Beside the password they are [no second factor](https://news.ycombinator.com/item?id=12162284) |
| Watch websites, domains and DNS | Other tools do it well |

Considered, and not built because too few people asked or the facts are not certain: a store for app
signing files, end dates of domains, a list of SSH keys, licence keys as a type of their own, price
history, and end dates of models at Google and AWS.

## Where the list of services comes from

Each service in `src/quotamesh/registry/services.toml` has the pattern of its keys, the usual names
of its variables, or both. Each check names the page of the service's documentation it follows and
the date it was read. All 108 checks were asked once with a made-up key on 24 December 2026: 101
gave the expected refusal. The other seven are explained in
[the notes](live-provider-notes.md). What a check does with a **valid** key rests on the
documentation, except for OpenAI and Gemini, which were tried with real keys.
