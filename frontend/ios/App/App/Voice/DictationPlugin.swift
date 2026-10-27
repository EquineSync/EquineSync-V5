@preconcurrency import AVFoundation
import Capacitor
import Foundation
import Speech
import UIKit

/// On-device dictation for typed notes (FF-48-R002; founder decision A21, 27 Oct 2026):
///
/// - Apple's SpeechAnalyzer only (iOS 26 and later). Audio goes from the microphone
///   straight to the on-device model. It is never written to disk and never sent
///   anywhere; only the words come back to the web view.
/// - Deliberate start and stop: the microphone is on only between `start` and
///   `stop`/`cancel`, and the web view shows that it is listening.
/// - Foreground only: leaving the screen or an audio interruption stops capture
///   and hands back what was heard so far as a private draft. There is no
///   background audio mode.
/// - Each capture has the web view's id; each finished phrase is a numbered segment.
///
/// The server switch (AI_FEATURES=voice_capture) decides whether the web view
/// offers this at all. Web and Android keep keyboard dictation.
@objc(EquineSyncDictationPlugin)
public class EquineSyncDictationPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "EquineSyncDictationPlugin"
    public let jsName = "EquineSyncDictation"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "availability", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "start", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "cancel", returnType: CAPPluginReturnPromise),
    ]

    /// The live capture, if any (a DictationCapture on iOS 26 and later).
    private var capture: AnyObject?
    private static let captureIdPattern = try! NSRegularExpression(pattern: "^[A-Za-z0-9_-]{8,80}$")

    @objc func availability(_ call: CAPPluginCall) {
        guard #available(iOS 26.0, *) else {
            call.resolve(["available": false, "reason": "ios_version"])
            return
        }
        Task { @MainActor in
            call.resolve(await DictationCapture.availability())
        }
    }

    @objc func start(_ call: CAPPluginCall) {
        guard #available(iOS 26.0, *) else {
            call.reject("Dictation needs iOS 26 or later", "ios_version")
            return
        }
        let captureId = call.getString("captureId") ?? ""
        guard Self.captureIdPattern.firstMatch(in: captureId, range: NSRange(captureId.startIndex..., in: captureId)) != nil else {
            call.reject("A capture id is required", "invalid_capture_id")
            return
        }
        Task { @MainActor in
            if self.capture != nil {
                call.reject("Dictation is already listening", "already_listening")
                return
            }
            let capture = DictationCapture(captureId: captureId) { [weak self] event in
                self?.notifyListeners("dictation", data: event)
            } onEnded: { [weak self] in
                self?.capture = nil
            }
            self.capture = capture
            do {
                try await capture.start()
                call.resolve(["captureId": captureId, "listening": true])
            } catch {
                self.capture = nil
                let reason = (error as? DictationError)?.reason ?? "start_failed"
                call.reject("Dictation could not start", reason)
            }
        }
    }

    @objc func stop(_ call: CAPPluginCall) {
        guard #available(iOS 26.0, *) else {
            call.reject("Dictation needs iOS 26 or later", "ios_version")
            return
        }
        Task { @MainActor in
            guard let capture = self.capture as? DictationCapture else {
                call.reject("Dictation is not listening", "not_listening")
                return
            }
            call.resolve(await capture.finish(reason: nil))
        }
    }

    @objc func cancel(_ call: CAPPluginCall) {
        guard #available(iOS 26.0, *) else {
            call.resolve(["cancelled": true])
            return
        }
        Task { @MainActor in
            if let capture = self.capture as? DictationCapture {
                await capture.cancel()
            }
            call.resolve(["cancelled": true])
        }
    }
}

struct DictationError: Error {
    let reason: String
}

/// One capture: microphone, format conversion and the on-device analyzer.
@available(iOS 26.0, *)
@MainActor
final class DictationCapture {
    /// A capture stops by itself after this long, so a forgotten one never keeps listening.
    static let maxSeconds: UInt64 = 300

    let captureId: String
    private let emit: ([String: Any]) -> Void
    private let onEnded: () -> Void
    private let engine = AVAudioEngine()
    private var analyzer: SpeechAnalyzer?
    private var input: AsyncStream<AnalyzerInput>.Continuation?
    private var resultsTask: Task<Void, Never>?
    private var limitTask: Task<Void, Never>?
    private var observers: [NSObjectProtocol] = []
    private var segments: [String] = []
    private var volatile = ""
    private var ended = false

    init(captureId: String, emit: @escaping ([String: Any]) -> Void, onEnded: @escaping () -> Void) {
        self.captureId = captureId
        self.emit = emit
        self.onEnded = onEnded
    }

    static func locale() async -> Locale? {
        await SpeechTranscriber.supportedLocale(equivalentTo: Locale.current)
    }

    static func availability() async -> [String: Any] {
        guard SpeechTranscriber.isAvailable else { return ["available": false, "reason": "unsupported_device"] }
        guard let locale = await locale() else { return ["available": false, "reason": "locale_unsupported"] }
        if AVAudioApplication.shared.recordPermission == .denied {
            return ["available": false, "reason": "microphone_denied", "locale": locale.identifier]
        }
        let transcriber = SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
        let installed = await AssetInventory.status(forModules: [transcriber]) == .installed
        // Not installed is still available: start fetches Apple's on-device model first.
        return ["available": true, "locale": locale.identifier, "modelInstalled": installed, "maxSeconds": maxSeconds]
    }

    func start() async throws {
        guard await AVAudioApplication.requestRecordPermission() else { throw DictationError(reason: "microphone_denied") }
        guard let locale = await Self.locale() else { throw DictationError(reason: "locale_unsupported") }
        let transcriber = SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
        if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
            emit(["type": "preparing", "captureId": captureId])
            try await request.downloadAndInstall()
        }
        guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) else {
            throw DictationError(reason: "no_audio_format")
        }

        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.record, mode: .spokenAudio, options: [])
        try session.setActive(true, options: [])

        let (stream, continuation) = AsyncStream<AnalyzerInput>.makeStream()
        input = continuation
        let analyzer = SpeechAnalyzer(modules: [transcriber])
        self.analyzer = analyzer

        resultsTask = Task { [weak self] in
            do {
                for try await result in transcriber.results {
                    let text = String(result.text.characters)
                    await MainActor.run { self?.received(text: text, isFinal: result.isFinal) }
                }
            } catch {
                // An analyzer error ends the capture; what was heard stays with the person.
                await MainActor.run { self?.interrupt(reason: "analyzer_error") }
            }
        }

        let node = engine.inputNode
        let micFormat = node.outputFormat(forBus: 0)
        let converter = micFormat == format ? nil : AVAudioConverter(from: micFormat, to: format)
        Self.tap(node, micFormat: micFormat, converter: converter, format: format, into: continuation)
        engine.prepare()
        try engine.start()
        try await analyzer.start(inputSequence: stream)

        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: UIApplication.willResignActiveNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.interrupt(reason: "left_screen") }
        })
        observers.append(center.addObserver(forName: AVAudioSession.interruptionNotification, object: session, queue: .main) { [weak self] note in
            let began = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt).flatMap(AVAudioSession.InterruptionType.init) == .began
            if began { Task { @MainActor in self?.interrupt(reason: "audio_interrupted") } }
        })
        limitTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: Self.maxSeconds * 1_000_000_000)
            if !Task.isCancelled { await MainActor.run { self?.interrupt(reason: "time_limit") } }
        }
        emit(["type": "listening", "captureId": captureId])
    }

    /// Built outside the main actor: Core Audio calls the tap on its own thread.
    nonisolated static func tap(_ node: AVAudioInputNode, micFormat: AVAudioFormat, converter: AVAudioConverter?,
                                format: AVAudioFormat, into continuation: AsyncStream<AnalyzerInput>.Continuation) {
        node.installTap(onBus: 0, bufferSize: 4096, format: micFormat) { buffer, _ in
            // The buffer goes only to the on-device analyzer: never to disk, never to a network.
            if let converted = convert(buffer, with: converter, to: format) {
                continuation.yield(AnalyzerInput(buffer: converted))
            }
        }
    }

    nonisolated static func convert(_ buffer: AVAudioPCMBuffer, with converter: AVAudioConverter?, to format: AVAudioFormat) -> AVAudioPCMBuffer? {
        guard let converter else { return buffer }
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * format.sampleRate / buffer.format.sampleRate) + 1
        guard let output = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity) else { return nil }
        var supplied = false
        var error: NSError?
        converter.convert(to: output, error: &error) { _, status in
            if supplied {
                status.pointee = .noDataNow
                return nil
            }
            supplied = true
            status.pointee = .haveData
            return buffer
        }
        return error == nil ? output : nil
    }

    private func received(text: String, isFinal: Bool) {
        guard !ended else { return }
        if isFinal {
            let phrase = text.trimmingCharacters(in: .whitespacesAndNewlines)
            volatile = ""
            guard !phrase.isEmpty else { return }
            segments.append(phrase)
            emit(["type": "segment", "captureId": captureId, "index": segments.count - 1, "text": phrase])
        } else {
            volatile = text
            emit(["type": "partial", "captureId": captureId, "text": text])
        }
    }

    private var heard: String {
        (segments + (volatile.isEmpty ? [] : [volatile])).joined(separator: " ")
    }

    private func stopAudio() {
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        input?.finish()
        input = nil
        limitTask?.cancel()
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
    }

    private func end() {
        ended = true
        resultsTask?.cancel()
        analyzer = nil
        onEnded()
    }

    /// Stop by the person (reason nil) or by the app; the words so far go back as a draft.
    func finish(reason: String?) async -> [String: Any] {
        guard !ended else { return ["captureId": captureId, "text": heard, "segments": segments, "interrupted": reason != nil] }
        stopAudio()
        try? await analyzer?.finalizeAndFinishThroughEndOfInput()
        await resultsTask?.value
        let text = heard
        let out: [String: Any] = ["captureId": captureId, "text": text, "segments": segments,
                                  "interrupted": reason != nil, "reason": reason ?? "stopped"]
        end()
        return out
    }

    private func interrupt(reason: String) {
        guard !ended else { return }
        Task { @MainActor in
            let result = await self.finish(reason: reason)
            self.emit(result.merging(["type": "interrupted"]) { current, _ in current })
        }
    }

    func cancel() async {
        guard !ended else { return }
        stopAudio()
        await analyzer?.cancelAndFinishNow()
        segments = []
        volatile = ""
        end()
    }
}
