# Compatibility

Binrunner reads Avid's `.avb` bin files and uses Media Composer's local API. Avid documents neither for outside
use, so either can change with any Media Composer release. This page says what was actually run, how Binrunner tells
you when your version differs, and what still works if the API changes or goes away.

## Tested
| Media Composer | macOS | Machine | Bin reads | Bin writes | Live API | Exports |
|---|---|---|---|---|---|---|
| 2026.8 (app version 26.8.0) | 26 | Apple silicon | yes | yes | yes | yes |
| 2024.10 (app version 24.10.0) | 26 | Apple silicon | not run | not run | schema only: 3 methods missing | not run |

2024.10: only the API schema was extracted and compared; Media Composer itself was not run. It has 49 API methods
where 2026.8 has 70, and lacks three that Binrunner calls: `GetListOfWindows` (the open-bin check in front of `pull`,
`version_cut`, `notes_in`, `output`, `open_bins` and the string-out tools), `DoCommand` and `MakeActiveWindow`
(`group_pair`). Expect those tools to fail there; the bin-file tools do not use the API.

Nothing else has been run: no other Media Composer version, no Intel Mac, no Windows, no shared (bin-locked)
projects on shared storage. "Tested" means run by hand and by the test suite against real reality-TV projects on
one Mac. It is not a guarantee.

## How Binrunner tells you
`status` returns a `compat` block:

- `media_composer`: the installed version. `tested`: whether it is in the table above.
- `api_schema_from`: the build `binrunner-setup` extracted the API schema from. After a Media Composer update the
  two differ; run `binrunner-setup --force`.
- `api_missing`: API methods Binrunner calls that your Media Composer does not have, each with the tools that need
  it. `binrunner-setup` prints the same list as warnings.
- `notes`: what to do about any of the above, in plain words.

## On a version that is not in the table
1. Run `binrunner-setup --force`, then `status`. Read `compat.notes`.
2. Use the read-only tools first (`list_bins`, `read_bin`, `bin_lint`, `dailies_report`, `seq_check`).
3. Before any write: duplicate the project (README, "Work on a duplicate of your project"), run the tool there,
   then run `seq_check` on the bin it wrote and open that bin in Media Composer.
4. Keep Media Composer's automatic updates off while a show is in progress. Update between shows, then repeat 1-3.

## If the local API changes or goes away
Binrunner has two legs. Only one depends on the API.

**Needs no API (bin files and media files only):** `list_projects`, `list_bins`, `read_bin`, `where_is`,
`what_changed`, `media_check`, `bin_lint`, `seq_check`, `pair_check`, `transcript_tracker`, `conform_check`,
`cue_sheet`, `legal_log`, `act_timing`, `turnover_sound`, `bible_keep`, `music_registry`, `bite_ledger`,
`duplicate_drift`, `handoff_notes`, `transcribe`, `prep_media`, `speech_index`, `speech_search`, `speakers`,
`picture_index`, `picture_search`. `dailies_report` loses only
Avid's own offline answer. The string-out bins of `paper_cut_in` and `stringout` and the edit step of
`online_cleanup` are written to the bin file directly.

**Needs the API (21 of its methods; `compat.api_missing` names the ones your version lacks):** knowing that Avid is
idle and which project is open (the guard in front of every write), `open_bins`, `pull` (subclips), `group_pair`,
`group_angles`, `link_media`, `version_cut`, `notes_in`, `project_tidy`, `label_sequences`, `tidy_exports`, the
duplicate and move steps of `online_cleanup`, markers on string-outs, and `output` / `turnover_package` (exports).

When the API does not answer, every tool in this group refuses (`API not answering`): none of them guesses whether
Avid is idle. Routes that would replace the API for these tools (AAF hand-off, driving the interface) are not built.

## Reporting a version
Open an issue with the `compat` block from `status` and what you ran. A version goes into the table only after the
write tools were run on it against a duplicate project and the results opened in Media Composer.
