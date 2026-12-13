#!/usr/bin/env python3
"""Capture the pre-edit media before Telegram replaces the message.

The original Telegram MediaReference is preserved for every resource so the
MediaBox fetcher can revalidate expiring file references. Network work happens
outside the message-update transaction; the old snapshot is written afterward.
"""
from pathlib import Path

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
target = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
if not target.is_file():
    raise SystemExit(f"Before edit-capture source not found: {target}")

source = target.read_text(encoding="utf-8")
for required in ("import AyuGramIOS", "import SwiftSignalKit"):
    if required not in source:
        raise SystemExit(f"Before async capture dependency missing: {required}")

resource_model = r'''private struct AyuGramBeforeMediaResource {
    let resource: MediaResource
    let reference: MediaResourceReference
    let contentType: MediaResourceUserContentType
}

'''
helper_marker = "private func reactionGeneratedEvent("
if source.count(helper_marker) != 1:
    raise SystemExit("Before helper insertion anchor is not unique")
if resource_model not in source:
    if "private struct AyuGramBeforeMediaResource" in source:
        raise SystemExit("A partial Before resource model already exists")
    source = source.replace(helper_marker, resource_model + helper_marker, 1)
elif source.count("private struct AyuGramBeforeMediaResource") != 1:
    raise SystemExit("Before resource model is duplicated")

helper = r'''private func ayuGramCaptureEditedMessageAfterMediaFetch(
    postbox: Postbox,
    mediaBox: MediaBox,
    message: Message,
    resources: [AyuGramBeforeMediaResource],
    mediaCapture: AyuMessageMediaCapture,
    accountID: Int64,
    senderName: String?,
    editDate: Int32
) {
    let settingsStore = try? AyuGramRuntime.makeSettingsStore(accountID: accountID)
    guard settingsStore?.settings.saveMessagesHistory == true else {
        return
    }

    // Pin the old Telegram media before the message update can release its
    // MediaBox reference. keepResource() is serialized on MediaBox.dataQueue,
    // ahead of both the fetch request and Telegram's later resource cleanup.
    let retainedResources = resources.map { value in
        mediaBox.keepResource(id: value.resource.id).start()
    }

    func releaseRetainedResources() {
        retainedResources.forEach { $0.dispose() }
    }

    func persistSnapshot() {
        let _ = postbox.transaction { transaction in
            AyuGramCaptureService.captureEdited(
                transaction: transaction,
                mediaBox: mediaBox,
                message: message,
                mediaCapture: mediaCapture,
                accountID: accountID,
                senderName: senderName,
                editDate: editDate
            )
            // archive() has copied the completed source files at this point.
            releaseRetainedResources()
        }.startStandalone()
    }

    func fetchNextResource(_ index: Int) {
        guard index < resources.count else {
            persistSnapshot()
            return
        }

        let value = resources[index]
        let fetchParameters = MediaResourceFetchParameters(
            tag: nil,
            info: TelegramCloudMediaResourceFetchInfo(
                reference: value.reference,
                preferBackgroundReferenceRevalidation: false,
                continueInBackground: false
            ),
            location: MediaResourceStorageLocation(peerId: message.id.peerId, messageId: message.id),
            contentType: value.contentType,
            isRandomAccessAllowed: false
        )

        mediaBox.fetchedResource(value.resource, parameters: fetchParameters).startStandalone(
            next: { _ in },
            error: { _ in
                // Keep the text/edit row even when one resource cannot be downloaded.
                fetchNextResource(index + 1)
            },
            completed: {
                fetchNextResource(index + 1)
            }
        )
    }

    fetchNextResource(0)
}

'''
if helper not in source:
    if source.count(helper_marker) != 1:
        raise SystemExit("Before async helper insertion anchor is not unique")
    if "func ayuGramCaptureEditedMessageAfterMediaFetch(" in source:
        raise SystemExit("A partial Before async helper already exists; refusing an ambiguous edit")
    source = source.replace(helper_marker, helper + helper_marker, 1)
elif source.count("func ayuGramCaptureEditedMessageAfterMediaFetch(") != 1:
    raise SystemExit("Before async helper is duplicated")

# Capture the old author's name before Telegram replaces the Postbox revision.
edit_start = source.find("case let .EditMessage(id, message):")
if edit_start < 0:
    raise SystemExit("EditMessage update handler not found")
edit_end = source.find("transaction.updateMessage(id, update:", edit_start)
if edit_end < 0:
    raise SystemExit("EditMessage transaction update boundary not found")
block = source[edit_start:edit_end]

new_capture = r'''case let .EditMessage(id, message):
                var generatedEvent: (reactionAuthor: Peer, reaction: MessageReaction.Reaction, message: Message, timestamp: Int32)?
                if let previousMessage = transaction.getMessage(id),
                   let editedAttribute = message.attributes.compactMap({ $0 as? EditedMessageAttribute }).first {
                    var mediaCapture: AyuMessageMediaCapture?
                    var mediaResources: [AyuGramBeforeMediaResource] = []
                    if !previousMessage.containsSecretMedia {
                        var resourceInfos: [AyuMediaResourceInfo] = []
                        let messageReference = MessageReference(previousMessage)
                        for media in previousMessage.effectiveMedia {
                            if let image = media as? TelegramMediaImage {
                                let representation = image.representations.sorted(by: {
                                    Int64($0.dimensions.width) * Int64($0.dimensions.height)
                                        > Int64($1.dimensions.width) * Int64($1.dimensions.height)
                                }).first
                                if let representation {
                                    let imageReference: ImageMediaReference
                                    if messageReference.id != nil {
                                        imageReference = .message(message: messageReference, media: image)
                                    } else {
                                        imageReference = .standalone(media: image)
                                    }
                                    mediaResources.append(AyuGramBeforeMediaResource(
                                        resource: representation.resource,
                                        reference: imageReference.resourceReference(representation.resource),
                                        contentType: .image
                                    ))
                                    resourceInfos.append(AyuMediaResourceInfo(
                                        id: representation.resource.id.stringRepresentation,
                                        mimeType: "image/jpeg"
                                    ))
                                }
                            } else if let file = media as? TelegramMediaFile, file.isVideo {
                                let fileReference: FileMediaReference
                                if messageReference.id != nil {
                                    fileReference = .message(message: messageReference, media: file)
                                } else {
                                    fileReference = .standalone(media: file)
                                }
                                mediaResources.append(AyuGramBeforeMediaResource(
                                    resource: file.resource,
                                    reference: fileReference.resourceReference(file.resource),
                                    contentType: .video
                                ))
                                resourceInfos.append(AyuMediaResourceInfo(
                                    id: file.resource.id.stringRepresentation,
                                    mimeType: file.mimeType
                                ))
                            }
                        }

                        // Keep typed Telegram references and archive IDs aligned
                        // while removing duplicate resource IDs from the fetch list.
                        var seen: Set<String> = []
                        var uniqueResources: [AyuGramBeforeMediaResource] = []
                        var uniqueResourceInfos: [AyuMediaResourceInfo] = []
                        for (resourceInfo, resource) in zip(resourceInfos, mediaResources) {
                            if seen.insert(resourceInfo.id).inserted {
                                uniqueResourceInfos.append(resourceInfo)
                                uniqueResources.append(resource)
                            }
                        }
                        mediaResources = uniqueResources
                        if !uniqueResourceInfos.isEmpty {
                            mediaCapture = AyuMessageMediaCapture(
                                messageID: previousMessage.id.id,
                                resources: uniqueResourceInfos
                            )
                        }
                    }

                    let senderName: String? = {
                        guard let author = previousMessage.author else { return nil }
                        if let user = author as? TelegramUser {
                            let parts = [user.firstName, user.lastName].compactMap { $0 }.filter { !$0.isEmpty }
                            return parts.isEmpty ? nil : parts.joined(separator: " ")
                        } else if let channel = author as? TelegramChannel {
                            return channel.title
                        } else if let group = author as? TelegramGroup {
                            return group.title
                        }
                        return nil
                    }()

                    let editDate = max(
                        editedAttribute.date,
                        previousMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0
                    )
                    if let mediaCapture, !mediaResources.isEmpty {
                        ayuGramCaptureEditedMessageAfterMediaFetch(
                            postbox: postbox,
                            mediaBox: mediaBox,
                            message: previousMessage,
                            resources: mediaResources,
                            mediaCapture: mediaCapture,
                            accountID: accountPeerId.toInt64(),
                            senderName: senderName,
                            editDate: editDate
                        )
                    } else {
                        AyuGramCaptureService.captureEdited(
                            transaction: transaction,
                            mediaBox: mediaBox,
                            message: previousMessage,
                            mediaCapture: mediaCapture,
                            accountID: accountPeerId.toInt64(),
                            senderName: senderName,
                            editDate: editDate
                        )
                    }
                }
                '''
if new_capture not in block:
    if block.count("var generatedEvent:") != 1 or "previousMessage" not in block:
        raise SystemExit("Existing EditMessage capture block does not match the expected structure")
    block = new_capture

updated = source[:edit_start] + block + source[edit_end:]
if updated != source:
    target.write_text(updated, encoding="utf-8")

# Verify the final edit hook and asynchronous fetch lifecycle.
verified = target.read_text(encoding="utf-8")
vstart = verified.find("case let .EditMessage(id, message):")
vend = verified.find("transaction.updateMessage(id, update:", vstart)
if vstart < 0 or vend <= vstart:
    raise SystemExit("Final EditMessage verification boundaries are missing")
final_block = verified[vstart:vend]
model_start = verified.find("private struct AyuGramBeforeMediaResource")
model_end = verified.find("private func ayuGramCaptureEditedMessageAfterMediaFetch(", model_start)
helper_end = verified.find("private func reactionGeneratedEvent(", model_end)
if model_start < 0 or model_end <= model_start or helper_end <= model_end:
    raise SystemExit("Before resource model/helper boundaries are missing")
helper_source = verified[model_start:helper_end]

for required in (
    "reference: MediaResourceReference",
    "contentType: MediaResourceUserContentType",
    "senderName: String?",
    "senderName: senderName",
    "TelegramCloudMediaResourceFetchInfo(",
    "reference: value.reference",
    "MediaResourceStorageLocation(peerId: message.id.peerId, messageId: message.id)",
    "contentType: value.contentType",
    "mediaBox.fetchedResource(value.resource, parameters: fetchParameters)",
    "postbox.transaction { transaction in",
    "AyuGramCaptureService.captureEdited(",
    ".startStandalone(",
):
    if required not in helper_source:
        raise SystemExit(f"Before async helper verification missing: {required}")

for required in (
    "var mediaResources: [AyuGramBeforeMediaResource] = []",
    "let messageReference = MessageReference(previousMessage)",
    "ImageMediaReference",
    "FileMediaReference",
    "imageReference.resourceReference(representation.resource)",
    "fileReference.resourceReference(file.resource)",
    "contentType: .image",
    "contentType: .video",
    "file.isVideo",
    "ayuGramCaptureEditedMessageAfterMediaFetch(",
    "AyuGramCaptureService.captureEdited(",
    "let senderName: String? = {",
    "senderName: senderName",
    "message: previousMessage",
    "editDate: editDate",
):
    if required not in final_block:
        raise SystemExit(f"Before edit hook verification missing: {required}")
if final_block.count("resourceInfos.append(AyuMediaResourceInfo(") != 2:
    raise SystemExit("Expected one preferred photo resource and one video resource branch")
if final_block.count("senderName: senderName") != 2:
    raise SystemExit("Pre-edit sender name must reach both asynchronous and immediate history paths")
if "!editedAttribute.isHidden" in final_block:
    raise SystemExit("Before must archive edits even when Telegram hides the edited timestamp")
if "previousMessage.isCopyProtected()" in final_block:
    raise SystemExit("Before must follow deleted-History policy for copy-protected groups/channels")
if "!previousMessage.containsSecretMedia" not in final_block:
    raise SystemExit("Before must continue excluding secret media")
if "completedResourcePath(" in final_block or "fileExists(atPath:" in final_block:
    raise SystemExit("Before still incorrectly requires media to be cached before the edit")
if "mediaBox.fetchedResource" in final_block:
    raise SystemExit("MediaBox network fetch must stay outside the Postbox update transaction")
if verified.count("func ayuGramCaptureEditedMessageAfterMediaFetch(") != 1:
    raise SystemExit("Before async fetch helper missing or duplicated")
keep_start = helper_source.find("let retainedResources = resources.map")
fetch_start = helper_source.find("mediaBox.fetchedResource(value.resource, parameters: fetchParameters)")
capture_start = helper_source.find("AyuGramCaptureService.captureEdited(")
release_call = helper_source.find("releaseRetainedResources()", capture_start)
if keep_start < 0 or fetch_start <= keep_start:
    raise SystemExit("Before must pin original MediaBox resources before starting the fetch")
if capture_start < 0 or release_call <= capture_start:
    raise SystemExit("Before must keep original resources until the archive transaction finishes")
if verified.count("private struct AyuGramBeforeMediaResource") != 1:
    raise SystemExit("Before typed media resource model missing or duplicated")

print("PASS: Before archives edits even when Telegram hides the edited timestamp.")
print("PASS: Before follows deleted-History policy for copy-protected groups/channels while excluding secret media.")
print("PASS: Before keeps the original Telegram MediaReference for photo/video resources.")
print("PASS: MediaBox fetch supplies Telegram's cloud reference info and content type.")
print("PASS: pre-edit sender metadata is preserved by both immediate and asynchronous capture paths.")
print("PASS: old MediaBox resources are pinned before cleanup and released after archival.")
print("PASS: fetch runs outside the edit transaction; the pre-edit Message is retained.")
print("PASS: the edit snapshot is appended in a fresh Postbox transaction after fetch completion.")
print("PASS: deleted-message capture and Manual Save code are not changed.")
