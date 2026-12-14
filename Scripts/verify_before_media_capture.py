#!/usr/bin/env python3
"""Verify Before media capture, Telegram references, async fetch and isolation."""
# [validate-simulator] Recheck multiline Save control and collision-free Before originals in saved/king.

from pathlib import Path

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
state_path = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
archive_path = root / "submodules/AyuGramIOS/Sources/AyuGramMediaArchive.swift"
capture_path = root / "submodules/AyuGramIOS/Sources/AyuGramCaptureService.swift"
store_path = root / "submodules/AyuGramIOS/Sources/AyuGramPostboxHistoryStore.swift"
menu_path = root / "submodules/TelegramUI/Sources/ChatInterfaceStateContextMenus.swift"
delete_path = root / "submodules/TelegramCore/Sources/TelegramEngine/Messages/DeleteMessages.swift"

for path in (state_path, archive_path, capture_path, store_path, menu_path, delete_path):
    if not path.is_file():
        raise SystemExit(f"Before verification source missing: {path}")

state = state_path.read_text(encoding="utf-8")
archive = archive_path.read_text(encoding="utf-8")
capture = capture_path.read_text(encoding="utf-8")
store = store_path.read_text(encoding="utf-8")
menu = menu_path.read_text(encoding="utf-8")
delete = delete_path.read_text(encoding="utf-8")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"Before verification failed: {message}")


# The old Postbox Message and the typed Telegram resources are captured before
# Telegram's update transaction replaces the old media.
edit_start = state.find("case let .EditMessage(id, message):")
edit_end = state.find("transaction.updateMessage(id, update:", edit_start)
require(edit_start >= 0 and edit_end > edit_start, "pre-edit update handler boundaries")
edit_block = state[edit_start:edit_end]

for marker in (
    "if let previousMessage = transaction.getMessage(id)",
    "let senderName: String? = {",
    "senderName: senderName",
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
    "FileMediaReference",
    "imageReference.resourceReference(representation.resource)",
    "fileReference.resourceReference(file.resource)",
    "contentType: .image",
    "contentType: .video",
    "resourceInfos.append(AyuMediaResourceInfo(",
    "zip(resourceInfos, mediaResources)",
    "ayuGramCaptureEditedMessageAfterMediaFetch(",
    "AyuGramCaptureService.captureEdited(",
    "message: previousMessage",
    "editDate: editDate",
):
    require(marker in edit_block, f"pre-edit capture marker {marker!r}")
require(edit_block.count("resourceInfos.append(AyuMediaResourceInfo(") == 2,
        "one preferred photo resource and one video resource branch")
require("completedResourcePath(" not in edit_block and "fileExists(atPath:" not in edit_block,
        "uncached originals must not be discarded before fetch")
require("mediaBox.fetchedResource" not in edit_block,
        "network fetch must not run inside the Postbox update transaction")
require(edit_block.count("senderName: senderName") == 2,
        "both asynchronous and immediate Before capture paths preserve the pre-edit sender")
require("!editedAttribute.isHidden" not in edit_block,
        "hidden edited timestamps must not suppress original-media capture")
require("previousMessage.isCopyProtected()" not in edit_block,
        "Before must use the same copy-protection policy as deleted-message History")
require("!previousMessage.containsSecretMedia" in edit_block,
        "Before must continue excluding secret media")
# The fetch helper must use Telegram's original message reference info so expired
# file references can be revalidated by the same code path as normal media loads.
model_start = state.find("private struct AyuGramBeforeMediaResource")
helper_start = state.find("private func ayuGramCaptureEditedMessageAfterMediaFetch(")
helper_end = state.find("private func reactionGeneratedEvent(", helper_start)
require(model_start >= 0 and helper_start > model_start and helper_end > helper_start,
        "typed media resource model and async helper boundaries")
helper = state[model_start:helper_end]
require("senderName: senderName" in helper,
        "async Before persistence preserves the pre-edit sender")
for marker in (
    "resource: MediaResource",
    "reference: MediaResourceReference",
    "senderName: String?",
    "senderName: senderName",
    "contentType: MediaResourceUserContentType",
    "resources: [AyuGramBeforeMediaResource]",
    "fetchedMediaResource(",
    "userLocation: .peer(message.id.peerId)",
    "userContentType: value.contentType",
    "reference: value.reference",
    "preferBackgroundReferenceRevalidation: false",
    "continueInBackground: false",
    "retry(2.0, maxDelay: 10.0, onQueue: Queue.concurrentDefaultQueue())",
    "mediaBox.keepResource(id: value.resource.id).start()",
    "fetchSignal.startStandalone(",
    "error: { _ in",
    "completed: {",
    "postbox.transaction { transaction in",
    "AyuGramCaptureService.captureEdited(",
    "retainedResources.forEach { $0.dispose() }",
    "releaseRetainedResources()",
    ".startStandalone(",
):
    require(marker in helper, f"Telegram fetch helper marker {marker!r}")
require("info: nil" not in helper, "cloud reference info must not be omitted")
require("tag: nil" not in helper and "isRandomAccessAllowed: false" not in helper,
        "Before must not bypass Telegram's standard media-fetch parameters")
require("saveMessagesHistory == true" in helper,
        "disabled edit history must not trigger background media downloads")
keep_start = helper.find("let retainedResources = resources.map")
fetch_start = helper.find("mediaBox.fetchedResource(value.resource, parameters: fetchParameters)")
capture_start = helper.find("AyuGramCaptureService.captureEdited(")
release_call = helper.find("releaseRetainedResources()", capture_start)
require(keep_start >= 0 and fetch_start > keep_start,
        "old MediaBox resources must be pinned before the fetch can race with message cleanup")
require(capture_start >= 0 and release_call > capture_start,
        "MediaBox resource pins must remain alive until the archive transaction completes")
require("fetchNextResource(index + 1)" in helper,
        "a failed fetch must not block preserving the text/edit row")

# Confirm the archive's MIME-to-extension map agrees with the resource metadata.
extension_start = archive.find("private static func pathExtension(for mimeType: String?)")
require(extension_start >= 0, "media archive extension helper")
extension_helper = archive[extension_start:]
for marker in (
    'case "image/jpeg":\n            return "jpg"',
    'case "video/mp4":\n            return "mp4"',
    'case "video/quicktime":\n            return "mov"',
):
    require(marker in extension_helper, f"archive extension mapping {marker!r}")

require("revisionSuffix: String? = nil" in archive, "Saved API must support a unique Before revision suffix")
require('let baseSavedStem = "account-\\(message.userID)-dialog-\\(message.dialogID)-message-\\(message.messageID)"' in archive,
        "default Saved naming prefix remains account/dialog/message scoped")
require('let savedStem = revisionSuffix.map { "\\(baseSavedStem)-\\($0)" } ?? baseSavedStem' in archive,
        "only callers supplying a revision suffix get a distinct Saved filename")

# Edited snapshots are isolated and queried newest-first for Before.
require('revisionKey: "edit-\\(editDate)-\\(UUID().uuidString)"' in capture,
        "each Before snapshot needs its own immutable media directory")
require("AyuGramPostboxHistoryStore.appendEdited(transaction: transaction, messages: [snapshot])" in capture,
        "edited snapshots must reach Postbox history")
revisions_start = store.find("public static func revisions(")
revisions_end = store.find("public static func appendDeleted", revisions_start)
require(revisions_start >= 0 and revisions_end > revisions_start, "revisions query boundaries")
revisions = store[revisions_start:revisions_end]
for marker in (
    "!$0.isDeleted",
    "$0.userID == userID",
    "$0.dialogID == dialogID",
    "$0.messageID == messageID",
    "messages.sorted { $0.fakeID > $1.fakeID }",
):
    require(marker in revisions, f"revision ordering/filter {marker!r}")

# Both Before entry points must select an existing archived media file.
require(menu.count('ContextMenuActionItem(text: "Before"') == 2,
        "exactly two Before entry points")
require('}), message.attributes.contains(where: { $0 is EditedMessageAttribute }), !message.containsSecretMedia {' in menu,
        "message-menu Before must stay visible in copy-protected groups/channels while excluding secret media")
require('if message.attributes.contains(where: { $0 is EditedMessageAttribute }) && !message.containsSecretMedia {' in menu,
        "gallery Before must use the same copy-protection policy")
require('}), message.attributes.contains(where: { $0 is EditedMessageAttribute }), !message.containsSecretMedia, !message.isCopyProtected() {' not in menu,
        "message-menu Before must not include the old copy-protection gate")
require('if message.attributes.contains(where: { $0 is EditedMessageAttribute }) && !message.containsSecretMedia && !isCopyProtected {' not in menu,
        "gallery Before must not include the old copy-protection gate")
require("No original media was saved for this edit" in menu,
        "the final menu must show the accurate missing-original diagnostic")
require("Original media was not cached before the edit." not in menu,
        "the final menu must not retain the outdated missing-cache message")
for marker in (
    "savedRevisions.first(where: { revision in",
    "values.first(where: { revision in",
    "FileManager.default.fileExists(atPath: path)",
    "AyuGramOriginalMediaPreviewController(message: revision)",
    "let previewNavigation = UINavigationController(rootViewController: preview)",
    "previewNavigation.modalPresentationStyle = .fullScreen",
    "private let message: AyuMessage",
    "self.navigationItem.rightBarButtonItem = UIBarButtonItem(",
    'title: "حفظ",',
    "#selector(saveOriginalMedia)",
    'AyuGramMediaArchive.saveToSaved(message: self.message, folderName: "king", revisionSuffix: "before-\\(self.message.fakeID)")',
    "let saved = AyuGramMediaArchive.saveToSaved(message: self.message, folderName: \"king\", revisionSuffix: \"before-\\(self.message.fakeID)\")",
    "limit: 500",
):
    require(marker in menu, f"Before UI media lookup {marker!r}")
require(menu.count("limit: 500") >= 2, "both Before entry points must inspect enough revisions")
require("func saveOriginalMedia()" in menu, "Before preview Save button action")
require("func closePreview()" in menu, "Before preview close action")
require("تم حفظ الوسائط الأصلية في AyuGram" in menu, "Before save success feedback")
require("تعذر حفظ الوسائط الأصلية" in menu, "Before save failure feedback")
require('folderName: "king"' in menu, "Before originals must use the existing saved/king folder")
require("AyuGramOriginalMediaPreviewController(message: originalMessage)" in menu,
        "gallery Before must also save the exact archived revision")
require(menu.count("AyuGramOriginalMediaPreviewController(message:") == 2,
        "both Before entry points must use the Save-capable original preview")
require("AyuGramOriginalMediaPreviewController(url:" not in menu,
        "no Before entry point may bypass the original-revision Save controller")

# Regression guards: Before must stay separate from deletion and Manual Save.
require("_internal_captureDeletedMessages(" in delete, "deleted-message capture route remains")
require("public static func captureDeleted(" in capture, "deleted-message capture service remains")
deleted_helper_start = delete.find("public func _internal_captureDeletedMessages(")
deleted_helper_end = delete.find("public func _internal_deleteMessages(", deleted_helper_start)
require(deleted_helper_start >= 0 and deleted_helper_end > deleted_helper_start,
        "deleted-message capture helper boundaries")
deleted_helper = delete[deleted_helper_start:deleted_helper_end]
require("let messages = resolvedMessages.filter { !$0.containsSecretMedia }" in deleted_helper,
        "deleted History must continue to capture non-secret media")
require("isCopyProtected()" not in deleted_helper,
        "deleted History copy-protection behavior must remain unchanged")
require('AyuGramMediaArchive.saveToSaved(message: savedSnapshot, folderName: "king")' in capture,
        "Manual Save remains routed to saved/king")
require("AyuGramBeforeMediaResource" not in delete,
        "Before-only resource selection must not alter DeleteMessages")

print("PASS: hidden edited timestamps do not suppress Before media capture.")
print("PASS: copy-protected groups/channels retain Before; secret media remains excluded.")
print("PASS: deleted-message capture keeps its existing copy-protected-media policy unchanged.")
print("PASS: Before preserves the old author's display name for users, groups and channels.")
print("PASS: Before selects the pre-edit photo/video even when not cached locally.")
print("PASS: Before uses Telegram's standard media fetch wrapper and peer location.")
print("PASS: failed media fetches receive bounded retries before the revision is persisted.")
print("PASS: fetch runs outside the update transaction and persists the old snapshot afterward.")
print("PASS: both Before UI entry points resolve an existing saved media file.")
print("PASS: Before Save copies the captured original to saved/king through the existing archive API.")
print("PASS: deleted-message capture and Manual Save saved/king routes remain separate.")
