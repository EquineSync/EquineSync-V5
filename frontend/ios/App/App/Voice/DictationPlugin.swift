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
            // The page asks this whenever it (re)loads. A capture still running
            // then has no page listening to it: a reload must never leave the
            // microphone on, so it is cancelled first.
            if let orphan = self.capture as? DictationCapture {
                await orphan.cancel()
            }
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
            }
            capture.onEnded = { [weak self, weak capture] in
                // Only this capture's own end clears the slot, never a newer one's.
                if let self, self.capture === capture { self.capture = nil }
            }
            self.capture = capture
            do {
                try await capture.start()
                call.resolve(["captureId": captureId, "listening": true])
            } catch {
                // start() has already torn everything down and ended the capture.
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
        // With an id, only that capture is cancelled, so a late cancel never stops a
        // newer one; without one (the page cleaning up after a reload), any capture is.
        let captureId = call.getString("captureId")
        Task { @MainActor in
            if let capture = self.capture as? DictationCapture, captureId == nil || capture.captureId == captureId {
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
///
/// `phase` is the single gate. It moves forward only, and it changes before any
/// await, so a stop, cancel or interruption that arrives mid-way can never be
/// undone by an earlier step resuming. Teardown runs once.
@available(iOS 26.0, *)
@MainActor
final class DictationCapture {
    /// A capture stops by itself after this long, so a forgotten one never keeps listening.
    static let maxSeconds: UInt64 = 300
    /// How long Stop waits for the last words after the input ends.
    static let finalWaitSeconds: UInt64 = 3

    enum Phase { case starting, listening, stopping, ended }

    let captureId: String
    var onEnded: () -> Void = {}
    private(set) var phase = Phase.starting
    private let emit: ([String: Any]) -> Void
    private let engine = AVAudioEngine()
    private var tapInstalled = false
    private var sessionActive = false
    private var analyzer: SpeechAnalyzer?
    private var input: AsyncStream<AnalyzerInput>.Continuation?
    private var resultsTask: Task<Void, Never>?
    private var limitTask: Task<Void, Never>?
    private var observers: [NSObjectProtocol] = []
    private var segments: [String] = []
    private var volatile = ""
    private var lastResult: [String: Any]?
    private var finishing: Task<[String: Any], Never>?
    private var cancelled = false

    init(captureId: String, emit: @escaping ([String: Any]) -> Void) {
        self.captureId = captureId
        self.emit = emit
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

    /// Throws if a stop or cancel arrived while start was waiting.
    private func stillStarting() throws {
        if phase != .starting { throw DictationError(reason: "cancelled") }
    }

    func start() async throws {
        do {
            guard await AVAudioApplication.requestRecordPermission() else { throw DictationError(reason: "microphone_denied") }
            try stillStarting()
            guard let locale = await Self.locale() else { throw DictationError(reason: "locale_unsupported") }
            try stillStarting()
            let transcriber = SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
            if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
                emit(["type": "preparing", "captureId": captureId])
                try await request.downloadAndInstall()
                try stillStarting()
            }
            guard let format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [transcriber]) else {
                throw DictationError(reason: "no_audio_format")
            }
            try stillStarting()

            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.record, mode: .spokenAudio, options: [])
            try session.setActive(true, options: [])
            sessionActive = true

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
                    // Only a live capture is interrupted by an analyzer error; a
                    // stopping or cancelled one is already ending.
                    await MainActor.run { self?.interrupt(reason: "analyzer_error") }
                }
            }

            let node = engine.inputNode
            let micFormat = node.outputFormat(forBus: 0)
            let converter = micFormat == format ? nil : AVAudioConverter(from: micFormat, to: format)
            Self.tap(node, micFormat: micFormat, converter: converter, format: format, into: continuation)
            tapInstalled = true
            engine.prepare()
            try engine.start()
            try await analyzer.start(inputSequence: stream)
            try stillStarting()
        } catch {
            await teardown(cancelAnalyzer: true)
            endNow()
            throw (error as? DictationError) ?? DictationError(reason: "start_failed")
        }

        phase = .listening
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: UIApplication.willResignActiveNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.interrupt(reason: "left_screen") }
        })
        observers.append(center.addObserver(forName: AVAudioSession.interruptionNotification, object: AVAudioSession.sharedInstance(), queue: .main) { [weak self] note in
            let began = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt).flatMap(AVAudioSession.InterruptionType.init) == .began
            if began { Task { @MainActor in self?.interrupt(reason: "audio_interrupted") } }
        })
        // A route change (headphones unplugged) stops the engine: say so rather than keep showing "listening".
        observers.append(center.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.interrupt(reason: "audio_route_changed") }
        })
        limitTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: Self.maxSeconds * 1_000_000_000)
            if !Task.isCancelled { await MainActor.run { self?.interrupt(reason: "time_limit") } }
        }
        // FF-48-R003: a lock or app switch while it was still starting came before the observer above; stop now
        // and say why, rather than keep the microphone on while the app is not on screen. (The card may show
        // "listening" until the interrupted event arrives; the microphone is already off.)
        if UIApplication.shared.applicationState != .active {
            interrupt(reason: "left_screen")
            return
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
        guard !cancelled, phase == .listening || phase == .stopping else { return }
        if isFinal {
            let phrase = text.trimmingCharacters(in: .whitespacesAndNewlines)
            volatile = ""
            guard !phrase.isEmpty else { return }
            segments.append(phrase)
            if phase == .listening { emit(["type": "segment", "captureId": captureId, "index": segments.count - 1, "text": phrase]) }
        } else {
            volatile = text
            if phase == .listening { emit(["type": "partial", "captureId": captureId, "text": text]) }
        }
    }

    private var heard: String {
        (segments + (volatile.isEmpty ? [] : [volatile])).joined(separator: " ")
    }

    /// Microphone, observers, timers, session and analyzer: safe to call more than once.
    private func teardown(cancelAnalyzer: Bool) async {
        if tapInstalled {
            engine.inputNode.removeTap(onBus: 0)
            tapInstalled = false
        }
        engine.stop()
        input?.finish()
        input = nil
        limitTask?.cancel()
        observers.forEach(NotificationCenter.default.removeObserver)
        observers = []
        if sessionActive {
            try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
            sessionActive = false
        }
        if cancelAnalyzer {
            resultsTask?.cancel()
            if let analyzer {
                // Never awaited: an analyzer that does not answer must not hold anything up.
                Task { await analyzer.cancelAndFinishNow() }
            }
        }
    }

    /// Frees the plugin's slot; runs once.
    private func endNow() {
        phase = .ended
        analyzer = nil
        let ended = onEnded
        onEnded = {}
        ended()
    }

    /// Starts the one stop of a listening capture. Every later caller awaits the same task.
    private func beginFinishing(reason: String?) -> Task<[String: Any], Never> {
        if let finishing { return finishing }
        phase = .stopping
        let task = Task { await self.collect(reason: reason) }
        finishing = task
        return task
    }

    private func collect(reason: String?) async -> [String: Any] {
        await teardown(cancelAnalyzer: false)  // the microphone is off from here on
        let analyzer = self.analyzer
        let results = resultsTask
        // The last words, but never an endless wait: finalising and reading race one deadline.
        await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
            let once = Once(done)
            Task { @MainActor in
                try? await analyzer?.finalizeAndFinishThroughEndOfInput()
                await results?.value
                once.resume()
            }
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: Self.finalWaitSeconds * 1_000_000_000)
                once.resume()
            }
        }
        resultsTask?.cancel()
        if let analyzer {
            // Finished or timed out, the analyzer is released; never awaited.
            Task { await analyzer.cancelAndFinishNow() }
        }
        let kept = !cancelled
        let result: [String: Any] = ["captureId": captureId, "text": kept ? heard : "", "segments": kept ? segments : [String](),
                                     "interrupted": reason != nil, "reason": cancelled ? "cancelled" : (reason ?? "stopped")]
        lastResult = result
        endNow()
        return result
    }

    /// Stop by the person (reason nil) or by the app; the words so far go back as a draft.
    func finish(reason: String?) async -> [String: Any] {
        switch phase {
        case .starting:
            // Stopped before it listened: nothing was heard.
            await teardown(cancelAnalyzer: true)
            endNow()
            return ["captureId": captureId, "text": "", "segments": [String](), "interrupted": reason != nil, "reason": reason ?? "stopped"]
        case .stopping:
            return await beginFinishing(reason: reason).value
        case .ended:
            return lastResult ?? ["captureId": captureId, "text": "", "segments": [String](), "interrupted": true, "reason": "already_stopped"]
        case .listening:
            return await beginFinishing(reason: reason).value
        }
    }

    private func interrupt(reason: String) {
        guard phase == .listening else { return }
        // The phase changes now, so a second interruption arriving at once does nothing,
        // and only this one sends the interrupted event.
        let task = beginFinishing(reason: reason)
        Task { @MainActor in
            let result = await task.value
            if !self.cancelled { self.emit(result.merging(["type": "interrupted"]) { current, _ in current }) }
        }
    }

    func cancel() async {
        switch phase {
        case .ended:
            return
        case .stopping:
            // A stop is collecting the words: it now keeps none, and the cancel
            // answers only once that stop has ended and freed the plugin's slot.
            cancelled = true
            segments = []
            volatile = ""
            resultsTask?.cancel()
            _ = await finishing?.value
        case .starting, .listening:
            cancelled = true
            segments = []
            volatile = ""
            await teardown(cancelAnalyzer: true)
            endNow()
        }
    }
}

/// Resumes a continuation once, whichever of its racers gets there first.
@MainActor
private final class Once {
    private var continuation: CheckedContinuation<Void, Never>?
    init(_ continuation: CheckedContinuation<Void, Never>) { self.continuation = continuation }
    func resume() {
        continuation?.resume()
        continuation = nil
    }
}
