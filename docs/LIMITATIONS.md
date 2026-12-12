# Limitations and behavior

Arch Drive mounts Google Drive with `rclone mount` and a full VFS cache. It is a streaming mount, not a sync client, and it is not a full POSIX filesystem. This page lists what differs from a local disk.

## Files and access

- **File locking.** Locks work only within this machine (`flock` is local). There are no locks across devices.
- **Concurrent access.** Programs on this machine share one cache and see consistent data. Edits from other devices appear after change polling (`--poll-interval`, default 1 minute). If two devices edit the same file, the last writer wins; there is no conflict detection.
- **Temp files and save-via-rename.** Many apps write a temp file and rename it over the original. This works, but each step is an upload to Drive, so expect extra traffic and short delays.
- **Rename and move.** Not atomic on Drive. Do not rely on a rename or move being all-or-nothing.
- **Metadata.** Permissions are synthetic (`--umask=077`, owner only). `chmod` and `chown` have no lasting effect. Modification time precision is limited.
- **Duplicate names.** Drive allows several files with one name in a folder. They show as one entry and rclone logs a notice.
- **Google Docs, Sheets, Slides.** They appear as exported Office files (.docx, .xlsx, .pptx) with unknown or approximate sizes. Edits upload as new Office files, not as native Google documents.
- **Delete.** Deleted files go to the Drive trash (`--drive-use-trash=true`), not permanent deletion.

## Uploads and the cache

- **Writes.** A file is written to the local cache, marked dirty, and uploaded after it is closed and `--vfs-write-back` has elapsed.
- **Large uploads.** Uploaded in chunks of `--drive-chunk-size`. If rclone restarts mid-upload, that file restarts from zero.
- **Retries.** Failed uploads retry with backoff. Drive rate limits (403 rateLimitExceeded) slow listing and uploads; rclone retries automatically.
- **Interrupted writes.** Dirty files survive a stop or crash and upload on the next start. They are lost only if the cache folder is deleted or the disk fails.
- **Shutdown and logout.** Pending uploads wait in the cache and resume at next start. "Unmounted" does not mean "nothing pending".
- **Offline.** Cached files stay readable. Uncached reads fail with an I/O error. Writes queue in the cache. Directory listings may be stale.
- **Reconnection.** If the mount fails, systemd restarts it with backoff from 5 s up to 300 s, with no restart limit. Exit codes 78, 79, 80 and 81 are not retried. See TROUBLESHOOTING.md.
- **Cache eviction.** `--vfs-cache-max-size` is a soft limit: open and dirty files are never evicted, and the check runs periodically, so the cache can exceed it. `--vfs-cache-min-free-space` is the safer stop.

## Defaults

Fixed: `--vfs-cache-mode=full`. Other cache modes break seeking or writing for ordinary applications. Also fixed: `--drive-use-trash=true`, `--umask=077`.

| Field | rclone flag | Default | Effect and trade-off |
|---|---|---|---|
| `vfs_cache_max_size` | `--vfs-cache-max-size` | 20G | Soft cache cap (`off` disables). Lower saves disk but re-downloads more. |
| `vfs_cache_max_age` | `--vfs-cache-max-age` | 168h | Evicts files not accessed for this long. Longer means better offline reads, more disk. |
| `vfs_cache_min_free_space` | `--vfs-cache-min-free-space` | 5G | Evicts when the cache disk has less free space (`off` disables). |
| `vfs_read_ahead` | `--vfs-read-ahead` | 128M | Extra data read ahead, buffered on disk. Larger helps streaming, wastes bandwidth on random reads. |
| `buffer_size` | `--buffer-size` | 32M | In-memory read buffer per open file. Larger uses more RAM. |
| `vfs_write_back` | `--vfs-write-back` | 5s | Delay after last use before upload. Longer batches rapid saves, but delays sync. |
| `dir_cache_time` | `--dir-cache-time` | 24h | How long listings are trusted. Safe at 24h because change polling refreshes them. |
| `poll_interval` | `--poll-interval` | 1m | How often Drive changes are fetched (minimum 10s in Arch Drive). Shorter sees remote edits sooner, more API calls. |
| `transfers` | `--transfers` | 4 | Parallel uploads (1 to 16). More is faster but uses more RAM and can hit rate limits. |
| `checkers` | `--checkers` | 8 | Parallel checks (1 to 32). |
| `drive_chunk_size` | `--drive-chunk-size` | 64M | Upload chunk size (8M to 256M). Larger is faster; RAM during uploads is up to `transfers` x chunk size (4 x 64M = 256 MiB by default). |

Options live in `~/.config/arch-drive/config.json` under `rclone` (or `$XDG_CONFIG_HOME/arch-drive/config.json`). Inspect the resulting command with `arch-drive-mount --dry-run`.
