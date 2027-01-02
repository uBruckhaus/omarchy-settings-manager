# Settings Manager reliability review

2 January 2027 · Omarchy · Codex and Antigravity (Agy)

## Scope and priorities

Agy independently inspected theme and wallpaper handling, asynchronous GTK work, sidebar state, presets, shortcuts and display recovery. Codex traced the update, restart and close paths, checked the reported cases against the implementation, then added fixes and regression tests. This was a targeted review of the paths most likely to interrupt work or silently change saved preferences.

## Findings and changes

| Priority | User-visible risk | Change and regression coverage |
| --- | --- | --- |
| High | A crash during a display reload could leave a bad mode active before confirmation appeared. | Arm a detached recovery process before the first write. Refuse the change if it cannot start. A subprocess exits in the middle of a simulated reload and a real helper restores the temporary state and Lua files. |
| High | A failed Simple Tile bar write could report a successful preset save. | Check each IPC result, undo completed changes on failure and report a failed rollback. Tests cover failure on the second key and failure writing the local file. |
| High | Closing the window during an install or save could terminate a worker. | Guard plugin jobs, app updates, theme and wallpaper actions, protected dialogs, presets and shortcut writes. Display recovery takes precedence. Ordinary background checks can finish independently. |
| High | Editing a key combination could replace a desktop action with the default launcher. | Restore the specific action and category after application discovery. Test editing, filtering and deliberately selecting the default action in GTK. |
| Medium | A quick sequence of preset changes could silently drop an unrelated edit. | Queue changes in order. Combine consecutive changes only for the same workspace and slider or limit. |
| Medium | An update check could report a clean system after a partial failure. Refresh during another check could be lost. | Treat failed or unavailable sources as incomplete, retain known updates and queue one follow-up check. Test offline responses, absent tools and repeated requests. |
| Medium | Browsing the application directory could block an update indefinitely. | Check executable paths inside the bundle. Test an open folder, a real helper and cancellation separately. |
| Medium | Gallery workers retained GTK pictures while cards were recycled or closed. | Keep widgets on the main loop, cancel obsolete requests and ignore stale results. Exercise closing during a slow preview request. This removes a lifetime hazard. A native crash was not reproduced. |
| Medium | A linked cache directory caused blank downloaded previews. | Resolve the configured cache base while refusing linked image files. Exercise the thumbnail subprocess with a temporary linked cache. |
| Medium | Switching from Wallpaper skipped saved look settings or rejected a valid image beyond the preview limit. | Share the theme-switch routine, check explicit selections independently of the 60-item preview cap and keep file validation. Test image 61, saved effects and damaged bytes. |
| Medium | Moving Settings into a hidden group could leave the group inaccessible. | Restore visibility on move, group deletion and loading an older saved layout. |

## Feature and design review

- Keep visible words for Apply, Install, Remove, Update and stop/restart consent. The compact controls use familiar symbols with a tooltip, an accessible name and a text fallback. The relevant guidance is [Google Material icon buttons](https://developer.android.com/develop/ui/compose/components/icon-button) and [GNOME tooltips](https://developer.gnome.org/hig/patterns/feedback/tooltips.html).
- Give the next update view a last-successful-check time per source and a retry action for just the failed source. This helps users distinguish offline results from current information.
- Consider a user-triggered restore action for a verified application backup. It should show both versions and obtain consent before closing a running application. A file backup alone cannot reverse an application data migration.
- Keep an explicit format hint for inactive themes. Switching accepts checked still JPEG, PNG and WebP files. GIF and BMP remain unavailable for this action. Any future conversion should use an isolated decoder with size limits.

## Remaining verification boundaries

The automated display test uses a stand-in compositor and a private home. A physical multi-monitor, HDR and hot-plug pass is still useful before release. Cross-process preset recovery is best effort if the shell disappears during rollback. The test suite substitutes temporary installations and test processes for personal application sessions. These checks do not establish that every hardware and network combination is free of defects.
