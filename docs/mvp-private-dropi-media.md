# Private media during prelaunch

The restricted admin vhost keeps `/wp-content/uploads/` closed, so images imported by Dropify answered 503 in the product list. The release now serves them to administrators through a route that was already allowed, `/wp-admin/index.php`. **Nginx is unchanged and no upload path is public.**

| Piece | File in Bakatá Core |
|---|---|
| Handler: login session, `manage_options`, `manage_woocommerce` and `edit_post`; then product, attachment parent, source hash, stored file, recorded thumbnail and JPEG content (≤ 4 MB) | `src/Commerce/bakata-private-dropi-media.php` |
| Loads the script below for administrators, in wp-admin only | `src/Commerce/bakata-private-dropi-media-admin.php` |
| Points the images **on screen** at the handler: product list, featured image, gallery and media library. Links, fields, attachment data and editor content keep the upload address, so the private one is never saved, mailed or published | `assets/js/private-dropi-media.js` |

**Delivery.** Production releases do not install must-use plugins; they mount Bakatá Core read-only. The files therefore ship inside Core, covered by the release manifest and digests. `bakata-core.php` loads the PHP files only while the prelaunch guard (`bakata_mvp_admin_guard`) is installed, so they switch off at launch, when uploads become public. Nothing is copied by hand. Rolling back the release removes them.

**History.** On 2026-12-11 a public upload route in Nginx was rejected by Foundation checks (run 48849037317) and this handler was deferred. That route remains rejected. The store owner selected the private handler on 2026-12-23; activation still requires the ordinary release authorization.

**Expected answers with the guard installed.** Anonymous: login redirect, no image. Logged in without `manage_options`: 403. Administrator with both capabilities: 200 `image/jpeg`. Unknown, altered or foreign file: 404. Direct `/wp-content/uploads/` URL: 503, even with an administrator session.

**Known limit.** Each image first requests its closed address (503) and then loads through the handler. Images placed inside a description stay broken in the editor until launch, because editor content is never touched.

**After activation**, check in a real browser: thumbnails in the product list and the media modal load from `index.php?bakata_private_media=…`; the same URL in a private window does not return the image; the direct upload URL still answers 503.

Fixtures: `scripts/test-private-dropi-media*.php`, run by `scripts/test_bci_release_targets.py`. The authorization fixture needs symlinks and runs on POSIX only.
