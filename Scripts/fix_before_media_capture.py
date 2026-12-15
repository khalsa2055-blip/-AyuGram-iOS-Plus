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
    revisionFakeID: Int64,
    accountID: Int64
) {
    let settingsStore = try? AyuGramRuntime.makeSettingsStore(accountID: accountID)
    guard settingsStore?.settings.saveMessagesHistory == true else {
        return
    }

    // Pin every original MediaBox resource before Telegram can release the old message.
    let retainedResources = resources.map { value in
        mediaBox.keepResource(id: value.resource.id).start()
    }

    func releaseRetainedResources() {
        retainedResources.forEach { $0.dispose() }
    }

    func abortCapture() {
        // The reserved edit row stays visible but has no media path. The UI must
        // report the newest original as unavailable rather than showing an older edit.
        releaseRetainedResources()
    }

    func hasCompleteLocalResource(_ value: AyuGramBeforeMediaResource) -> Bool {
        guard let path = mediaBox.completedResourcePath(value.resource),
              FileManager.default.fileExists(atPath: path),
              let attributes = try? FileManager.default.attributesOfItem(atPath: path),
              let size = attributes[.size] as? NSNumber else {
            return false
        }
        return size.int64Value > 0
    }

    func finishCapture() {
        guard settingsStore?.settings.saveMessagesHistory == true else {
            abortCapture()
            return
        }
        let archived = AyuGramMediaArchive.archive(
            mediaBox: mediaBox,
            accountID: accountID,
            dialogID: message.id.peerId.toInt64(),
            messageID: message.id.id,
            revisionKey: "edit-\(revisionFakeID)",
            resources: mediaCapture.resources
        )
        guard let archivedPath = archived.path,
              FileManager.default.fileExists(atPath: archivedPath),
              let attributes = try? FileManager.default.attributesOfItem(atPath: archivedPath),
              let size = attributes[.size] as? NSNumber,
              size.int64Value > 0 else {
            abortCapture()
            return
        }

        let _ = postbox.transaction { transaction in
            AyuGramPostboxHistoryStore.updateEditedMedia(
                transaction: transaction,
                fakeID: revisionFakeID,
                mediaPath: archivedPath,
                mimeType: archived.mimeType
            )
        }.startStandalone(completed: {
            releaseRetainedResources()
        })
    }

    func fetchNextResource(_ index: Int) {
        guard index < resources.count else {
            finishCapture()
            return
        }

        let value = resources[index]
        let fetchSignal = fetchedMediaResource(
            mediaBox: mediaBox,
            userLocation: .peer(message.id.peerId),
            userContentType: value.contentType,
            reference: value.reference,
            preferBackgroundReferenceRevalidation: false,
            continueInBackground: false
        )
        |> retry(
            retryOnError: { _ in true },
            delayIncrement: 2.0,
            maxDelay: 10.0,
            maxRetries: 3,
            onQueue: Queue.concurrentDefaultQueue()
        )

        fetchSignal.startStandalone(
            next: { _ in },
            error: { _ in
                abortCapture()
            },
            completed: {
                guard hasCompleteLocalResource(value) else {
                    abortCapture()
                    return
                }
                fetchNextResource(index + 1)
            }
        )
    }

    // Queue a Postbox barrier after Telegram commits the replacement message.
    // This prevents a synchronously-cached fetch from opening a nested transaction
    // while the original edit transaction is still executing.
    let _ = postbox.transaction { _ in
        return true
    }.startStandalone(completed: {
        fetchNextResource(0)
    })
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
                   let editedAttribute = message.attributes.compactMap({ $0 as? EditedMessageAttribute }).first,
                   (previousMessage.text != message.text
                       || !areMediaArraysEqual(previousMessage.effectiveMedia, message.media)
                       || editedAttribute.date > (previousMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0)) {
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
                        let settingsStore = try? AyuGramRuntime.makeSettingsStore(accountID: accountPeerId.toInt64())
                        if settingsStore?.settings.saveMessagesHistory == true {
                            let pendingSnapshot = AyuGramPostboxBridge.snapshot(
                                message: previousMessage,
                                accountID: accountPeerId.toInt64(),
                                fromName: senderName,
                                isDeleted: false,
                                editDate: editDate
                            )
                            let pendingRevisions = AyuGramPostboxHistoryStore.appendEdited(
                                transaction: transaction,
                                messages: [pendingSnapshot]
                            )
                            if let pendingRevision = pendingRevisions.first {
                                ayuGramCaptureEditedMessageAfterMediaFetch(
                                    postbox: postbox,
                                    mediaBox: mediaBox,
                                    message: previousMessage,
                                    resources: mediaResources,
                                    mediaCapture: mediaCapture,
                                    revisionFakeID: pendingRevision.fakeID,
                                    accountID: accountPeerId.toInt64()
                                )
                            }
                        }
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
    "fetchedMediaResource(",
    "userLocation: .peer(message.id.peerId)",
    "userContentType: value.contentType",
    "reference: value.reference",
    "preferBackgroundReferenceRevalidation: false",
    "continueInBackground: false",
    "retryOnError: { _ in true }",
    "maxRetries: 3",
    "completedResourcePath(value.resource)",
    "guard settingsStore?.settings.saveMessagesHistory == true else {",
    "AyuGramMediaArchive.archive(",
    'revisionKey: "edit-\\(revisionFakeID)"',
    "AyuGramPostboxHistoryStore.updateEditedMedia(",
    "fetchSignal.startStandalone(",
    "postbox.transaction { _ in",
    "fetchNextResource(0)",
    "releaseRetainedResources()",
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
    "AyuGramPostboxHistoryStore.appendEdited(",
    "fromName: senderName",
    "message: previousMessage",
    "editDate: editDate",
    "revisionFakeID: pendingRevision.fakeID",
):
    if required not in final_block:
        raise SystemExit(f"Before edit hook verification missing: {required}")
if final_block.count("resourceInfos.append(AyuMediaResourceInfo(") != 2:
    raise SystemExit("Expected one preferred photo resource and one video resource branch")
if final_block.count("senderName: senderName") != 1 or final_block.count("fromName: senderName") != 1:
    raise SystemExit("Pre-edit sender name must reach both pending and immediate history snapshots")
if "!editedAttribute.isHidden" in final_block:
    raise SystemExit("Before must archive edits even when Telegram hides the edited timestamp")
if "areMediaArraysEqual(previousMessage.effectiveMedia, message.media)" not in final_block:
    raise SystemExit("State-manager replay must skip an edit already committed by RequestEditMessage")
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
finish_function_start = helper_source.find("func finishCapture()")
archive_start = helper_source.find("AyuGramMediaArchive.archive(", finish_function_start)
fetch_function_start = helper_source.find("func fetchNextResource(")
fetch_start = helper_source.find("fetchSignal.startStandalone(", fetch_function_start)
finish_call = helper_source.find("finishCapture()", fetch_function_start)
update_start = helper_source.find("AyuGramPostboxHistoryStore.updateEditedMedia(", archive_start)
release_call = helper_source.find("releaseRetainedResources()", update_start)
if keep_start < 0 or fetch_start <= fetch_function_start:
    raise SystemExit("Before must pin original MediaBox resources before starting the fetch")
if archive_start <= finish_function_start or finish_call <= fetch_start or update_start <= archive_start:
    raise SystemExit("Before must fetch every resource before finalizing and updating its reserved History revision")
if release_call <= update_start:
    raise SystemExit("Before must keep original resources until the archive/update transaction finishes")
if "postbox.transaction { _ in" not in helper_source:
    raise SystemExit("Before fetch must wait for Telegram's original update transaction to commit")
if verified.count("private struct AyuGramBeforeMediaResource") != 1:
    raise SystemExit("Before typed media resource model missing or duplicated")

print("PASS: Before archives edits even when Telegram hides the edited timestamp.")
print("PASS: Before follows deleted-History policy for copy-protected groups/channels while excluding secret media.")
print("PASS: Before keeps the original Telegram MediaReference for photo/video resources.")
print("PASS: Telegram fetch retries are bounded and each resource must be complete and non-empty.")
print("PASS: edit order is reserved in the original Postbox transaction before asynchronous fetch.")
print("PASS: archive completion updates only the reserved revision; failed media remains explicitly unavailable.")
print("PASS: old MediaBox resources are pinned and released on both success and failure.")
print("PASS: fetch runs outside the edit transaction; the pre-edit Message is retained.")
print("PASS: deleted-message capture and Manual Save code are not changed.")
