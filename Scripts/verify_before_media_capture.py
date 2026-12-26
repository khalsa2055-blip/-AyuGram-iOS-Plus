#!/usr/bin/env python3
# [build-device-ipa] Validate legacy QuickLook removal before producing device IPAs.
# [build-device-ipa] Rebuild the native Before viewer for image and video crash regression.
"""Verify the complete Before capture lifecycle, ordering, archive and UI behavior."""
# [validate-simulator] Run against the exact post-patch Swift source used by the iPhone IPA.

from pathlib import Path
import re

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
state_path = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
archive_path = root / "submodules/AyuGramIOS/Sources/AyuGramMediaArchive.swift"
capture_path = root / "submodules/AyuGramIOS/Sources/AyuGramCaptureService.swift"
store_path = root / "submodules/AyuGramIOS/Sources/AyuGramPostboxHistoryStore.swift"
settings_path = root / "submodules/AyuGramIOS/Sources/AyuSettings.swift"
settings_store_path = root / "submodules/AyuGramIOS/Sources/AyuSettingsStore.swift"
menu_path = root / "submodules/TelegramUI/Sources/ChatInterfaceStateContextMenus.swift"
delete_path = root / "submodules/TelegramCore/Sources/TelegramEngine/Messages/DeleteMessages.swift"
request_edit_path = root / "submodules/TelegramCore/Sources/PendingMessages/RequestEditMessage.swift"
telegram_core_build_path = root / "submodules/TelegramCore/BUILD"
ayugram_build_path = root / "submodules/AyuGramIOS/BUILD"

for path in (state_path, archive_path, capture_path, store_path, settings_path, settings_store_path, menu_path, delete_path, request_edit_path, telegram_core_build_path, ayugram_build_path):
    if not path.is_file():
        raise SystemExit(f"Before verification source missing: {path}")

state = state_path.read_text(encoding="utf-8")
archive = archive_path.read_text(encoding="utf-8")
capture = capture_path.read_text(encoding="utf-8")
store = store_path.read_text(encoding="utf-8")
settings = settings_path.read_text(encoding="utf-8")
settings_store = settings_store_path.read_text(encoding="utf-8")
menu = menu_path.read_text(encoding="utf-8")
delete = delete_path.read_text(encoding="utf-8")
request_edit = request_edit_path.read_text(encoding="utf-8")
telegram_core_build = telegram_core_build_path.read_text(encoding="utf-8")
ayugram_build = ayugram_build_path.read_text(encoding="utf-8")
ui_patch_path = root / "../Scripts/apply_four_feature_ui.py"
if not ui_patch_path.is_file():
    raise SystemExit(f"Before UI patch script missing: {ui_patch_path}")
ui_patch = ui_patch_path.read_text(encoding="utf-8")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"Before verification failed: {message}")


# Guard the patch generator itself: the Telegram source can contain multiple
# UIKit imports, so AVKit insertion must target the first import without a
# global exactly-one replacement. This prevents the prior pre-build abort.
require('import_anchor = menu.find("import UIKit\\n")' in ui_patch,
        "Before AVKit insertion must tolerate repeated UIKit imports")
require('menu.count("import AVKit") != 1' in ui_patch,
        "Before patch must enforce exactly one AVKit import")
require('replace_once(menu, "import UIKit\\n"' not in ui_patch,
        "Before AVKit insertion must not require a unique UIKit import")
require("legacy_preview_controller_pattern" in ui_patch,
        "Before patch must remove the original QLPreviewController subclass before inserting AVKit")
require('preview_marker = "private extension DateFormatter {\\n"' in ui_patch,
        "Before patch must insert its AVKit controller even when no AyuGram-named controller exists")

# Regression fixture: the upstream AyuGram patch used names without the
# "Media" infix. Both its item helper and controller must be stripped.
legacy_fixture = """private final class AyuGramOriginalPreviewItem: NSObject, QLPreviewItem {
    private let url: URL
    init(url: URL) { self.url = url }
    var previewItemURL: URL? { url }
}

private final class AyuGramOriginalPreviewController: QLPreviewController, QLPreviewControllerDataSource {
    init(url: URL) { super.init(nibName: nil, bundle: nil) }
    required init?(coder: NSCoder) { fatalError("legacy") }
    func numberOfPreviewItems(in controller: QLPreviewController) -> Int { 1 }
}

private extension DateFormatter {
}
"""
legacy_item_fixture_pattern = re.compile(
    r"(?ms)^private (?:final )?class [A-Za-z_][A-Za-z0-9_]*: NSObject, QLPreviewItem \\{.*?^\\}\\n"
)
legacy_controller_fixture_pattern = re.compile(
    r"(?ms)^private (?:final )?class [A-Za-z_][A-Za-z0-9_]*: QLPreviewController, QLPreviewControllerDataSource \\{.*?^\\}\\n"
)
clean_fixture = legacy_item_fixture_pattern.sub("", legacy_fixture)
clean_fixture = legacy_controller_fixture_pattern.sub("", clean_fixture)
require("QLPreviewItem" not in clean_fixture and "QLPreviewController" not in clean_fixture,
        "legacy item and controller fixture must both be fully removed")
require("private extension DateFormatter" in clean_fixture,
        "QuickLook cleanup must preserve the AVKit insertion anchor")


# Capture the exact previous Telegram Message before the Postbox update replaces it.
edit_start = state.find("case let .EditMessage(id, message):")
edit_end = state.find("transaction.updateMessage(id, update:", edit_start)
require(edit_start >= 0 and edit_end > edit_start, "pre-edit update handler boundaries")
edit_block = state[edit_start:edit_end]

for marker in (
    "if let previousMessage = transaction.getMessage(id)",
    "let senderName: String? = {",
    "fromName: senderName",
    "guard let author = previousMessage.author else { return nil }",
    "author as? TelegramUser",
    "author as? TelegramChannel",
    "author as? TelegramGroup",
    "return channel.title",
    "return group.title",
    "var mediaResources: [AyuGramBeforeMediaResource] = []",
    "image.representations.sorted(by:",
    "}).first",
    "let messageReference = MessageReference(previousMessage)",
    "ImageMediaReference",
    "AnyMediaReference",
    "FileMediaReference",
    "image.videoRepresentations",
    "image.video",
    "videoRepresentation.resource",
    ".media(media: anyImageReference, resource: videoRepresentation.resource)",
    "imageReference.resourceReference(representation.resource)",
    "fileReference.resourceReference(file.resource)",
    "contentType: .image",
    "contentType: .video",
    "resourceInfos.append(AyuMediaResourceInfo(",
    "zip(resourceInfos, mediaResources)",
    "AyuGramPostboxHistoryStore.appendEdited(",
    "ayuGramCaptureEditedMessageAfterMediaFetch(",
    "revisionFakeID: pendingRevision.fakeID",
    "AyuGramCaptureService.captureEdited(",
    "message: previousMessage",
    "editDate: editDate",
):
    require(marker in edit_block, f"pre-edit capture marker {marker!r}")
require(edit_block.count("resourceInfos.append(AyuMediaResourceInfo(") == 4,
        "photo, image video representations, embedded video and file-video resources")
require("completedResourcePath(" not in edit_block and "fileExists(atPath:" not in edit_block,
        "the old resource must not be rejected merely because it is not cached")
require("mediaBox.fetchedResource" not in edit_block,
        "network work must stay outside Telegram's update transaction")
require("previousMessage.isCopyProtected()" not in edit_block,
        "Before must work in copy-protected groups and channels")
require("!previousMessage.containsSecretMedia" in edit_block,
        "secret media must remain excluded")
require("!previousMessage.containsSecretMedia" in edit_block and "let editedAttribute" not in edit_block,
        "secret-media edits must be skipped without relying on Telegram's edited timestamp")
require("message.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0" in edit_block,
        "optional edit timestamps remain a secondary change signal when available")
reserve_at = edit_block.find("AyuGramPostboxHistoryStore.appendEdited(")
fetch_helper_at = edit_block.find("ayuGramCaptureEditedMessageAfterMediaFetch(")
require(reserve_at >= 0 and fetch_helper_at > reserve_at,
        "the edit row must reserve its chronological position before starting network fetch")
require("fromName: senderName" in edit_block,
        "the pending revision must preserve the original sender")

# Inspect the async fetch helper and resource lifetime.
model_start = state.find("private struct AyuGramBeforeMediaResource")
helper_start = state.find("private func ayuGramCaptureEditedMessageAfterMediaFetch(")
helper_end = state.find("private func reactionGeneratedEvent(", helper_start)
require(model_start >= 0 and helper_start > model_start and helper_end > helper_start,
        "typed media resource model and async helper boundaries")
helper = state[model_start:helper_end]

for marker in (
    "resource: MediaResource",
    "reference: MediaResourceReference",
    "contentType: MediaResourceUserContentType",
    "resources: [AyuGramBeforeMediaResource]",
    "revisionFakeID: Int64",
    "fetchedMediaResource(",
    "userLocation: .peer(message.id.peerId)",
    "userContentType: value.contentType",
    "reference: value.reference",
    "preferBackgroundReferenceRevalidation: false",
    "continueInBackground: false",
    "retryOnError: { _ in true }",
    "delayIncrement: 2.0",
    "maxDelay: 10.0",
    "maxRetries: 3",
    "guard settingsStore?.settings.saveMessagesHistory == true else {",
    "mediaBox.keepResource(id: value.resource.id).start()",
    "func hasCompleteLocalResource(_ value: AyuGramBeforeMediaResource) -> Bool",
    "completedResourcePath(value.resource)",
    "func hasCompleteArchivedResources(_ firstResourcePath: String, resourceCount: Int) -> Bool",
    "for index in 0..<resourceCount",
    'lastPathComponent.hasPrefix("\\(index).")',
    "fileValues?.isRegularFile == true",
    "(fileValues?.fileSize ?? 0) > 0",
    "hasCompleteArchivedResources(archivedPath, resourceCount: resources.count)",
    "if hasCompleteLocalResource(value)",
    "FileManager.default.fileExists(atPath: path)",
    "size.int64Value > 0",
    "fetchSignal.startStandalone(",
    "error: { _ in",
    "abortCapture()",
    "completed: {",
    "AyuGramMediaArchive.archive(",
    'revisionKey: "edit-\\(revisionFakeID)"',
    "AyuGramPostboxHistoryStore.updateEditedMedia(",
    "fakeID: revisionFakeID",
    "postbox.transaction { _ in",
    "startStandalone(completed: {",
    "mediaPath: archivedPath",
    "releaseRetainedResources()",
    ".startStandalone(completed:",
):
    require(marker in helper, f"Telegram fetch/lifetime marker {marker!r}")
require("retry(2.0, maxDelay: 10.0, onQueue:" not in helper,
        "media fetch retry must be bounded by a retry count")
require("tag: nil" not in helper and "isRandomAccessAllowed: false" not in helper,
        "Before must use Telegram's normal fetch parameters")
require("saveMessagesHistory == true" in helper,
        "disabled edit history must not trigger background media downloads")
require("public var saveMessagesHistory = true" in settings,
        "edit-history capture is enabled by default")
require("private static func mergeLegacyDefaults(defaults: Any, stored: Any) throws -> Any" in settings_store,
        "legacy edit-history settings can be migrated safely")
require("Self.mergeLegacyDefaults(defaults: defaultsObject, stored: storedObject)" in settings_store,
        "legacy settings migration preserves stored user values and fills missing defaults")
require("try persist(self.cached)" in settings_store,
        "migrated settings are written back before use")
keep_start = helper.find("let retainedResources = resources.map")
finish_function_start = helper.find("func finishCapture()")
archive_start = helper.find("AyuGramMediaArchive.archive(", finish_function_start)
fetch_function_start = helper.find("func fetchNextResource(")
fetch_start = helper.find("fetchSignal.startStandalone(", fetch_function_start)
finish_call = helper.find("finishCapture()", fetch_function_start)
update_start = helper.find("AyuGramPostboxHistoryStore.updateEditedMedia(", archive_start)
release_after_update = helper.find("releaseRetainedResources()", update_start)
require(keep_start >= 0 and fetch_function_start > keep_start and fetch_start > fetch_function_start,
        "MediaBox resources must be pinned before the fetch")
finish_guard_start = helper.find("guard index < resources.count else", fetch_function_start)
require(archive_start > finish_function_start
        and finish_guard_start > fetch_function_start
        and finish_call > finish_guard_start
        and finish_call < fetch_start
        and update_start > archive_start,
        "archive and row update must run only after the resource loop reaches its completed state")
complete_archive_at = helper.find("hasCompleteArchivedResources(archivedPath, resourceCount: resources.count)")
require(archive_start < complete_archive_at < update_start,
        "Before must validate every archived media part before publishing its saved path")
require(release_after_update > update_start,
        "resource pins must remain alive through archive and Postbox update")
barrier_start = helper.find("postbox.transaction { _ in")
barrier_fetch_start = helper.find("fetchNextResource(0)", barrier_start)
require(barrier_start > fetch_start and barrier_fetch_start > barrier_start,
        "network fetch must wait for the original Telegram update transaction to commit")
remote_error_block = helper.split("error: { _ in", 1)[1].split("completed:", 1)[0]
require("error: { _ in" in helper and "abortCapture()" in remote_error_block,
        "a failed bounded fetch must never be treated as success when no complete local copy exists")
require("if hasCompleteLocalResource(value)" in remote_error_block
        and "fetchNextResource(index + 1)" in remote_error_block,
        "a failed media reference refresh may continue only when the original local resource is complete")
require(remote_error_block.find("if hasCompleteLocalResource(value)") < remote_error_block.find("abortCapture()"),
        "Before must verify the local file before deciding whether to abort")
require("fetchNextResource(index + 1)" in helper.split("completed:", 1)[1],
        "successful resources must advance through all media parts")
remote_value_at = helper.find("let value = resources[index]", fetch_function_start)
remote_cache_at = helper.find("if hasCompleteLocalResource(value)", remote_value_at)
remote_fetch_at = helper.find("let fetchSignal = fetchedMediaResource(", remote_value_at)
require(remote_value_at >= 0 and remote_cache_at > remote_value_at and remote_fetch_at > remote_cache_at,
        "remote Before must accept a complete local resource before attempting a network refresh")
remote_error = helper.split("error: { _ in", 1)[1].split("completed:", 1)[0]
require("if hasCompleteLocalResource(value)" in remote_error
        and "fetchNextResource(index + 1)" in remote_error
        and "abortCapture()" in remote_error,
        "remote Before must fall back to a completed local copy when reference refresh fails")

# TelegramCore imports AyuGramIOS from both the local and incoming edit paths.
# The Bazel graph must reflect that dependency, and AyuGramIOS must stay Postbox-only
# to prevent a module cycle.
require('"//submodules/AyuGramIOS:AyuGramIOS",' in telegram_core_build,
        "TelegramCore Bazel target must depend on AyuGramIOS")
require('"//submodules/Postbox:Postbox",' in ayugram_build,
        "AyuGramIOS must depend on Postbox for its persisted message history")
require('"//submodules/TelegramCore:TelegramCore"' not in ayugram_build
        and '"//submodules/TelegramUI:TelegramUI"' not in ayugram_build,
        "AyuGramIOS must not introduce a circular TelegramCore/TelegramUI dependency")

# Local edits use RequestEditMessage, which applies the RPC response to Postbox
# directly before AccountStateManager replays the same update. Original resources
# must therefore be fetched and pinned before the RPC response replaces the message.
require("import AyuGramIOS" in request_edit,
        "TelegramCore RequestEditMessage must be connected to AyuGram")
request_helper_start = request_edit.find("private func ayuGramPrepareRequestEditMedia(")
request_helper_end = request_edit.find("private func requestEditMessageInternal(", request_helper_start)
require(request_helper_start >= 0 and request_helper_end > request_helper_start,
        "RequestEditMessage pre-edit media preparation helper boundaries")
request_helper = request_edit[request_helper_start:request_helper_end]
for marker in (
    "AyuGramRequestEditMediaPreparation",
    "AyuGramRequestEditMediaResource",
    "message.containsSecretMedia",
    "image.representations.sorted(by:",
    "image.videoRepresentations",
    "image.video",
    "file.isVideo",
    "ImageMediaReference",
    "FileMediaReference",
    "reference: value.reference",
    "fetchedMediaResource(",
    "retryOnError: { _ in true }",
    "maxRetries: 3",
    "postbox.mediaBox.keepResource(id: value.resource.id).start()",
    "func hasCompleteLocalResource(_ value: AyuGramRequestEditMediaResource) -> Bool",
    "postbox.mediaBox.completedResourcePath(value.resource)",
    "if hasCompleteLocalResource(value)",
    "|> map { _ in hasCompleteLocalResource(value) }",
    "combineLatest(fetchSignals)",
    "resources.map { value -> Signal<Bool, NoError> in",
    "|> mapToSignal { _ -> Signal<Bool, FetchResourceError> in",
    "|> then(.single(true))",
    "return .single(false)",
):
    require(marker in request_helper, f"RequestEditMessage prefetch marker {marker!r}")
local_cache_at = request_helper.find("if hasCompleteLocalResource(value)")
local_network_fetch_at = request_helper.find("let fetchSignal: Signal<Bool, NoError> = fetchedMediaResource(")
require(local_cache_at >= 0 and local_network_fetch_at > local_cache_at,
        "local RequestEdit must reuse a completed MediaBox resource before attempting a network fetch")

request_internal = request_edit[request_helper_end:]
prepare_call = request_internal.find("let beforeEditPreparation = ayuGramPrepareRequestEditMedia(")
request_rpc = request_internal.find("let editResponseSignal = network.request(Api.functions.messages.editMessage(")
request_join = request_internal.find("return combineLatest(", request_rpc)
fetch_gate = request_internal.find("beforeEditPreparation.fetchSignal |> mapError { error -> RequestEditMessageInternalError in", request_rpc)
response_gate = request_internal.find("editResponseSignal", request_rpc)
request_result_map = request_internal.find("|> mapToSignal { mediaFetchSucceeded, result -> Signal<RequestEditMessageResult, RequestEditMessageInternalError> in", request_join)
require(prepare_call >= 0 and request_rpc > prepare_call and request_join > request_rpc
        and fetch_gate > request_rpc and response_gate > request_rpc and request_result_map > request_join,
        "original media prefetch must start before the local edit RPC and gate Postbox replacement")
require("switch error {}" in request_internal[fetch_gate:request_result_map],
        "prefetch NoError must be exhaustively converted to the edit RPC error type")
require("beforeEditPreparation.retainedResources.forEach { $0.dispose() }" in request_internal
        and "|> afterDisposed {" in request_internal,
        "local RequestEdit resources must stay pinned through response application and then release")

edit_response_start = request_internal.find("case .updateEditMessage(let data):")
edit_response_end = request_internal.find("case .updateNewMessage(let data):", edit_response_start)
channel_response_start = request_internal.find("case .updateEditChannelMessage(let data):")
channel_response_end = request_internal.find("case .updateNewChannelMessage(let data):", channel_response_start)
require(edit_response_start >= 0 and edit_response_end > edit_response_start,
        "local user/bot EditMessage RPC response boundary")
require(channel_response_start >= 0 and channel_response_end > channel_response_start,
        "local channel EditMessage RPC response boundary")
for label, block in (
    ("updateEditMessage", request_internal[edit_response_start:edit_response_end]),
    ("updateEditChannelMessage", request_internal[channel_response_start:channel_response_end]),
):
    capture_at = block.find("ayuGramCaptureRequestEditSnapshot(")
    replacement_at = block.find("return .update(message.withUpdatedLocalTags")
    require(capture_at >= 0 and replacement_at > capture_at,
            f"{label} must capture its old Message before replacing Postbox media")
    require("mediaCapture: mediaFetchSucceeded ? beforeEditPreparation.mediaCapture : nil" in block,
            f"{label} must use the original resource references prepared before the RPC")
require(request_internal.count("mediaCapture: mediaFetchSucceeded ? beforeEditPreparation.mediaCapture : nil") == 2,
        "failed local prefetch must not archive incomplete original media in either edit path")
require("|> mapToSignal { _ -> Signal<Bool, FetchResourceError> in" in request_helper
        and "|> then(.single(true))" in request_helper,
        "local prefetch must emit success only after the complete fetch finishes")
require("|> `catch` { _ -> Signal<Bool, NoError> in" in request_helper
        and "return .single(false)" in request_helper,
        "failed local prefetch must remain distinguishable from successful media fetch")
require(request_edit.count("ayuGramCaptureRequestEditSnapshot(") == 3,
        "one local pre-edit capture helper and exactly two RPC update call sites")

# AccountStateManager may replay the same local RPC update after RequestEditMessage
# already committed it. That path must ignore an identical current/new revision.
require("areMediaArraysEqual(previousMessage.effectiveMedia, message.media)" in edit_block
        and "message.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0" in edit_block,
        "state-manager replay must deduplicate a local edit already committed by RequestEditMessage without requiring an edited attribute")

# The archive has to copy every resource and return nil on any incomplete set.
require("guard copiedResourceCount == resources.count, let firstPath else" in archive,
        "archive must reject partially copied albums/files")
require("revisionKey: String? = nil" in archive and "revisionKey.map" in archive,
        "each media revision must have an immutable private directory")
extension_start = archive.find("private static func pathExtension(for mimeType: String?)")
require(extension_start >= 0, "media archive MIME extension helper")
extension_helper = archive[extension_start:]
for marker in (
    'case "image/jpeg":\n            return "jpg"',
    'case "video/mp4":\n            return "mp4"',
    'case "video/quicktime":\n            return "mov"',
):
    require(marker in extension_helper, f"archive extension mapping {marker!r}")

# The pending row is updated by stable account/revision IDs after the media
# archive finishes. Support both the pre-SQLite Postbox implementation and the
# final SQLite implementation that replaces it later in the build workflow.
require("public static func updateEditedMedia(" in store,
        "History store must support completing a reserved edited revision")
postbox_update = "state.messages.firstIndex(where: { $0.userID == userID && $0.fakeID == fakeID && !$0.isDeleted })"
sqlite_update = "UPDATE history SET media_path=?, mime_type=? WHERE user_id=? AND fake_id=? AND is_deleted=0"
if postbox_update in store:
    require("FileManager.default.fileExists(atPath: mediaPath)" in store,
            "Postbox media completion must reject missing archive files")
elif sqlite_update in store:
    require("userID: Int64" in store and "fakeID: Int64" in store
            and "sqlite3_changes(database) == 1" in store
            and "FileManager.default.fileExists(atPath: mediaPath)" in store,
            "SQLite media completion must update exactly one account-scoped pending revision")
else:
    raise SystemExit("Before media completion method has neither Postbox nor SQLite implementation")

postbox_duplicate_gate = "let duplicate = deleted && state.messages.contains"
sqlite_duplicate_gate = "guard message.isDeleted else {"
require(postbox_duplicate_gate in store or sqlite_duplicate_gate in store,
        "same-second edited revisions must remain distinct in Postbox and SQLite")

clear_start = store.find("public static func clearAll(")
require(clear_start >= 0, "History clearAll method is missing")
# The first verification runs against the original Postbox store, where
# clearAll is followed by the private append helper. A second verification
# runs after the SQLite conversion, where cacheReceived follows clearAll.
# Accept both real layouts and slice only through the next method.
clear_end_candidates = [
    store.find("private static func append(", clear_start),
    store.find("public static func cacheReceived(", clear_start),
]
clear_end_candidates = [position for position in clear_end_candidates if position > clear_start]
clear_end = min(clear_end_candidates) if clear_end_candidates else -1
require(clear_end > clear_start, "History clearAll method boundaries")
clear_body = store[clear_start:clear_end]
if "state.messages.removeAll()" in clear_body:
    require("var state = read(transaction: transaction)" in clear_body
            and "AyuPostboxHistoryState()" not in clear_body,
            "Postbox History clear must preserve the monotonic fakeID counter")
elif 'for table in ["history", "received_cache"]' in clear_body:
    require('for table in ["history", "received_cache"]' in clear_body
            and "DELETE FROM \\(table) WHERE user_id=\\(accountID)" in clear_body
            and "DELETE FROM sqlite_sequence" not in clear_body,
            "SQLite History clear must not reset AUTOINCREMENT revision IDs")
else:
    raise SystemExit("History clearAll must preserve revision IDs during pending Before downloads")

revisions_start = store.find("public static func revisions(")
if revisions_start < 0:
    raise SystemExit("History revision query is missing")
if postbox_update in store:
    revisions_end = store.find("public static func appendDeleted", revisions_start)
    require(revisions_end > revisions_start, "Postbox revision query boundaries")
    revisions = store[revisions_start:revisions_end]
    for marker in (
        "!$0.isDeleted",
        "$0.userID == userID",
        "$0.dialogID == dialogID",
        "$0.messageID == messageID",
        "messages.sorted { $0.fakeID > $1.fakeID }",
    ):
        require(marker in revisions, f"Postbox revision ordering/filter {marker!r}")
else:
    revisions_end = store.find("// MARK: - History writes", revisions_start)
    require(revisions_end > revisions_start, "SQLite revision query boundaries")
    revisions = store[revisions_start:revisions_end]
    require("is_deleted=0 ORDER BY fake_id DESC LIMIT ?" in revisions,
            "SQLite revisions must be scoped to edited rows and returned newest first")

# Explicit Save must still use the existing collision-safe saved/king flow.
require("revisionSuffix: String? = nil" in archive, "Saved API must support a unique Before revision suffix")
require('let baseSavedStem = "account-\\(message.userID)-dialog-\\(message.dialogID)-message-\\(message.messageID)"' in archive,
        "default Saved naming prefix remains account/dialog/message scoped")
require('let savedStem = revisionSuffix.map { "\\(baseSavedStem)-\\($0)" } ?? baseSavedStem' in archive,
        "Before Save must use an isolated filename without changing Manual Save naming")

# Both UI entry points must inspect the newest edit, not fall back to an older successful revision.
require(menu.count('ContextMenuActionItem(text: "Before"') == 2,
        "exactly two Before entry points")
message_before_guard = 'if !message.containsSecretMedia,\n            AyuGramRuntime.settings(accountID: context.account.peerId.toInt64())?.saveMessagesHistory != false {'
require(message_before_guard in menu,
        "message-menu Before remains available after media removal while edit-history capture is enabled")
message_before_guard_start = menu.find(message_before_guard)
message_before_action = menu.find('ContextMenuActionItem(text: "Before"', message_before_guard_start)
require(message_before_guard_start >= 0 and message_before_action > message_before_guard_start,
        "the history-only Before guard must directly precede its menu action")
require("message.effectiveMedia.contains(where: { media in" not in menu[message_before_guard_start:message_before_action],
        "message-menu Before must not depend on current media still existing")
require('if !message.containsSecretMedia && AyuGramRuntime.settings(accountID: context.account.peerId.toInt64())?.saveMessagesHistory != false {' in menu,
        "gallery Before uses the same setting and secret-media policy")
require('}), message.attributes.contains(where: { $0 is EditedMessageAttribute }), !message.containsSecretMedia, !message.isCopyProtected() {' not in menu,
        "message-menu Before must not contain the old copy-protection gate")
require('if message.attributes.contains(where: { $0 is EditedMessageAttribute }) && !message.containsSecretMedia && !isCopyProtected {' not in menu,
        "gallery Before must not contain the old copy-protection gate")
require('if message.attributes.contains(where: { $0 is EditedMessageAttribute }) && !message.containsSecretMedia' not in menu,
        "gallery Before visibility must not require Telegram's edited marker")
require('if message.attributes.contains(where: { $0 is EditedMessageAttribute }), !message.containsSecretMedia' not in menu,
        "message-menu Before visibility must not require Telegram's edited marker")
require("values.first(where:" not in menu and "savedRevisions.first(where:" not in menu,
        "Before must not silently show an older edit when the newest media failed")
require("values.first" in menu and "savedRevisions.first" in menu,
        "both UI entry points must resolve the newest revision first")
require("The latest original media is unavailable" in menu,
        "missing latest media must show an accurate fetch/archive diagnostic")
require("Original media was not cached before the edit." not in menu,
        "the outdated cache-only diagnostic must be absent")
for marker in (
    "FileManager.default.fileExists(atPath: path)",
    "AyuGramOriginalMediaPreviewController(message: revision)",
    "AyuGramOriginalMediaPreviewController(message: originalMessage)",
    "let previewNavigation = UINavigationController(rootViewController: preview)",
    "previewNavigation.modalPresentationStyle = .fullScreen",
    "private final class AyuGramOriginalMediaPreviewController: UIViewController",
    "private let message: AyuMessage",
    "import AVKit",
    "AVPlayerViewController()",
    "AVPlayer(url: self.item)",
    "UIImage(contentsOfFile: self.item.path)",
    "(attributes[.type] as? FileAttributeType) == .typeRegular",
    "size.int64Value > 0",
    'title: "حفظ",',
    "#selector(saveOriginalMedia)",
    'AyuGramMediaArchive.saveToSaved(message: self.message, folderName: "king", revisionSuffix: "before-\\(self.message.fakeID)")',
    "limit: 500",
):
    require(marker in menu, f"Before UI marker {marker!r}")
require(menu.count("limit: 500") >= 2, "both Before entry points must inspect enough history")
require("func saveOriginalMedia()" in menu and "func closePreview()" in menu,
        "Before preview must have working Save and Close actions")
require("تم حفظ الوسائط الأصلية في AyuGram" in menu and "تعذر حفظ الوسائط الأصلية" in menu,
        "Before Save success/failure feedback")
require('folderName: "king"' in menu, "Before originals must use saved/king")
require("AyuGramOriginalMediaPreviewController(url:" not in menu,
        "no Before entry point may bypass the Save-capable preview")
require("QLPreviewController" not in menu and "QLPreviewItem" not in menu,
        "Before preview must remove all legacy QuickLook controller and item types")
require("AyuGramOriginalMediaPreviewItem" not in menu,
        "Before must not leave the unused QuickLook preview-item helper after AVKit migration")
require("legacy_preview_item_pattern" in ui_patch,
        "Before UI patch must explicitly strip the legacy QuickLook preview-item helper")
require("legacy_preview_controller_pattern" in ui_patch,
        "Before UI patch must replace the legacy QuickLook controller declaration")
require('preview_marker = "private extension DateFormatter {\\n"' in ui_patch,
        "Before UI patch must insert the AVKit viewer when the original QuickLook class name differs")
require("import AVKit" in menu,
        "Before image/video preview must use the native AVKit viewer")

# Regression guards: do not rewrite deleted capture, Manual Save or the saved/king route.
require("_internal_captureDeletedMessages(" in delete, "deleted-message capture route remains")
require("public static func captureDeleted(" in capture, "deleted-message capture service remains")
deleted_helper_start = delete.find("public func _internal_captureDeletedMessages(")
deleted_helper_end = delete.find("public func _internal_deleteMessages(", deleted_helper_start)
require(deleted_helper_start >= 0 and deleted_helper_end > deleted_helper_start,
        "deleted-message capture helper boundaries")
deleted_helper = delete[deleted_helper_start:deleted_helper_end]
require("let messages = resolvedMessages.filter { !$0.containsSecretMedia }" in deleted_helper,
        "deleted History continues to capture non-secret media")
require("isCopyProtected()" not in deleted_helper,
        "deleted History must keep its existing protected-group policy")
require('AyuGramMediaArchive.saveToSaved(message: savedSnapshot, folderName: "king")' in capture,
        "Manual Save continues to use saved/king")
manual_save_start = capture.find("public static func saveNow")
manual_save_end = capture.find("public static func captureEdited", manual_save_start)
require(manual_save_start >= 0 and manual_save_end > manual_save_start,
        "Manual Save implementation boundaries remain intact")
manual_save_body = capture[manual_save_start:manual_save_end]
require('AyuGramMediaArchive.saveToSaved(message: savedSnapshot, folderName: "king")' in manual_save_body,
        "Manual Save keeps its original save/king output path")
require("revisionFakeID" not in manual_save_body,
        "Before-only revision identifiers must not alter Manual Save file naming")
require("AyuGramBeforeMediaResource" not in delete,
        "Before-only resource selection must not leak into DeleteMessages")

print("PASS: pre-edit Telegram Message and author are captured before Postbox replacement.")
print("PASS: copy-protected groups/channels remain supported; secret media stays excluded.")
print("PASS: Before fetch retries are bounded; every media resource must be complete and non-empty.")
print("PASS: failed downloads do not create a falsely successful media archive.")
print("PASS: edit order is reserved before network fetch and updated by its own stable fakeID.")
print("PASS: same-second/media-only edits remain distinct and newest-first.")
print("PASS: both Before entry points report the newest revision rather than falling back to older media.")
print("PASS: Before Save still copies the exact original to saved/king.")
print("PASS: deleted-message capture, SQLite/Postbox History and Manual Save routes remain separate.")
