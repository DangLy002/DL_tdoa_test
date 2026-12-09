import Foundation
import Combine
import CoreLocation
import NearbyInteraction
import UIKit
import OSLog

// All shared mutable audit state is protected by this lock.
private final class CallbackAudit: @unchecked Sendable {
    private let lock = NSLock()
    private var entries = 0
    private var identities: [ObjectIdentifier: String] = [:]
    func attach(_ session: NISession) -> String {
        lock.lock(); defer { lock.unlock() }
        let id = UUID().uuidString
        identities[ObjectIdentifier(session)] = id
        return id
    }
    func enter(_ session: NISession) -> (count: Int, identity: String) {
        lock.lock(); defer { lock.unlock() }
        entries += 1
        return (entries, identities[ObjectIdentifier(session)] ?? "unregistered")
    }
    func count() -> Int {
        lock.lock(); defer { lock.unlock() }
        return entries
    }
}

enum LogLevel: String, CaseIterable {
    case info = "INFO"
    case success = "OK"
    case packet = "PKT"
    case warning = "WARN"
    case error = "ERR"
}

struct LogEntry: Identifiable, Hashable {
    let id = UUID()
    let timestamp: Date
    let level: LogLevel
    let message: String

    private static let formatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss.SSS"
        return f
    }()

    var timeString: String {
        Self.formatter.string(from: timestamp)
    }

    var formattedLine: String {
        "[\(timeString)] [\(level.rawValue)] \(message)"
    }
}

@MainActor
final class DLTDOAManager: NSObject, ObservableObject {
    @Published var isSupported: Bool = false
    @Published var supportReason: String = "Checking device capabilities..."
    @Published var locationStatusText: String = "Unknown"
    @Published var isAuthorizedForLocation: Bool = false

    // Requested is not proof of receiving. Suspended sessions remain stoppable.
    @Published private(set) var sessionRequested = false
    @Published private(set) var lifecycleState = "Idle"
    private var suspended = false
    private var pendingResume = false
    private var configuredNetworkID: Int?
    @Published var isRunning: Bool = false
    @Published var statusMessage: String = "Idle"
    @Published var logs: [LogEntry] = []
    @Published var logRawPackets: Bool = true
    @Published private(set) var lastDiagnosticReport = ""
    @Published private(set) var reportReason = "No automatic report yet"
    private var diagnosticLogLines: [String] = []
    private var runStartedAt: Date?
    private var runNetworkID = "none"
    private var timeoutReportCaptured = false

    func diagnosticReport(reason: String = "Manual export") -> String {
        let iso = ISO8601DateFormatter()
        return [
            "DL-TDoA app diagnostics — \(reason)",
            "Generated: \(iso.string(from: Date()))",
            "Source: this app only. iOS public APIs do not expose nearbyd system logs to this app.",
            "Run start: \(runStartedAt.map { iso.string(from: $0) } ?? "none")",
            "Session: \(sessionAuditIdentity); run network ID: \(runNetworkID); configured network ID: \(networkIdentifierText)",
            "Device: \(UIDevice.current.model); OS: \(UIDevice.current.systemVersion)",
            "DL-TDoA supported: \(isSupported); \(supportReason)",
            "App: \(applicationStateText); location: \(locationStatusText); running: \(isRunning); lifecycle: \(lifecycleState); requested: \(sessionRequested); pendingResume: \(pendingResume)",
            "NI: \(niState); receive: \(receiveStatus); solver: \(solverState)",
            "Lifetime delegate entries: raw=\(callbackAudit.count()) accepted=\(acceptedDelegateEntryCount) stale=\(rejectedDelegateEntryCount)",
            "Measurement window (Clear Measurements resets): callbacks=\(callbackCount) empty=\(emptyCallbackCount) measurements=\(totalMeasurementsReceived) anchors=\(observationsByAddress.count)",
            "Last accepted callback: \(lastCallbackAt.map { iso.string(from: $0) } ?? "none")",
            "App history since launch/explicit clear; includes earlier runs. Packet logs may be disabled/throttled; not every RF packet.",
            diagnosticLogLines.joined(separator: "\n")
        ].joined(separator: "\n")
    }

    private func captureDiagnosticReport(_ reason: String) {
        reportReason = reason
        lastDiagnosticReport = diagnosticReport(reason: reason)
    }

    @Published var networkIdentifierText: String = "707406378"

    @Published var observationsByAddress: [Int: AnchorObservation] = [:]
    @Published var solvedPosition: SolvedPosition?
    @Published var smoothedPosition: SolvedPosition?
    @Published var positionTrail: [SIMD2<Double>] = []
    @Published var updateRateHz: Double = 0.0
    @Published var totalMeasurementsReceived: Int = 0
    private var recentCallbackTimes: [Date] = []

    // Lifetime totals: Clear Measurements does not reset callback-path evidence.
    @Published var rawDelegateEntryCount = 0
    @Published var acceptedDelegateEntryCount = 0
    @Published var rejectedDelegateEntryCount = 0
    @Published var sessionAuditIdentity = "none"
    nonisolated private let callbackAudit = CallbackAudit()
    nonisolated private let auditLogger = Logger(subsystem: "DLTDOAReceiver", category: "CallbackAudit")
    private let niDelegateQueue = DispatchQueue(label: "DLTDOAReceiver.NISessionDelegate")
    @Published var callbackCount = 0
    @Published var emptyCallbackCount = 0
    @Published var niState = "Idle"
    @Published var solverState = "Waiting for measurements"
    @Published var receiveStatus = "No callback yet"
    private var watchdog: Task<Void, Never>?
    private var lastCallbackAt: Date?

    private let locationManager = CLLocationManager()
    private var niSession: NISession?
    private var pendingStartAfterAuth = false
    private var sessionStartedAt: TimeInterval?

    private var applicationStateText: String {
        switch UIApplication.shared.applicationState {
        case .active: return "active"
        case .inactive: return "inactive"
        case .background: return "background"
        @unknown default: return "unknown"
        }
    }

    @objc private func applicationLifecycleChanged(_ notification: Notification) {
        auditLogger.notice("application lifecycle session=\(self.sessionAuditIdentity, privacy: .public) event=\(notification.name.rawValue, privacy: .public) state=\(self.applicationStateText, privacy: .public)")
        appendLog(.info, "Lifecycle: \(notification.name.rawValue), state=\(applicationStateText)")
        if notification.name == UIApplication.didBecomeActiveNotification {
            resumeIfReady()
        }
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
    }
    private var lastPacketLogTime: Date = .distantPast

    override init() {
        super.init()
        for name in [UIApplication.didBecomeActiveNotification,
                     UIApplication.willResignActiveNotification,
                     UIApplication.didEnterBackgroundNotification,
                     UIApplication.willEnterForegroundNotification] {
            NotificationCenter.default.addObserver(self, selector: #selector(applicationLifecycleChanged(_:)), name: name, object: nil)
        }
        locationManager.delegate = self
        refreshCapabilities()
        updateLocationStatus(locationManager.authorizationStatus)
        appendLog(.info, "App initialized. \(supportReason)")
        appendLog(.info, "OS: \(UIDevice.current.systemVersion)")
    }

    func refreshCapabilities() {
        if #available(iOS 26.0, *) {
            let cap = NISession.deviceCapabilities
            isSupported = cap.supportsDLTDOAMeasurement
            supportReason = isSupported
                ? "Device supports DL-TDoA (UWB)"
                : "This iPhone / OS does not report supportsDLTDOAMeasurement"
        } else {
            isSupported = false
            supportReason = "Requires iOS 26.0 or later for NIDLTDOAConfiguration"
        }
    }

    func requestLocationPermission() {
        appendLog(.info, "Requesting When-In-Use location authorization...")
        locationManager.requestWhenInUseAuthorization()
    }

    func startSession() {
        guard !sessionRequested && !pendingStartAfterAuth else { return }
        guard isSupported else {
            statusMessage = "DL-TDoA unsupported on this device/OS."
            appendLog(.error, statusMessage)
            return
        }

        let auth = locationManager.authorizationStatus
        if auth == .notDetermined {
            pendingStartAfterAuth = true
            sessionRequested = true
            lifecycleState = "Authorization pending"
            statusMessage = "Waiting for location authorization..."
            requestLocationPermission()
            return
        }

        guard auth == .authorizedWhenInUse || auth == .authorizedAlways else {
            statusMessage = "Location authorization denied. Enable in Settings."
            appendLog(.error, statusMessage)
            return
        }

        guard let netID = Int(networkIdentifierText.trimmingCharacters(in: .whitespacesAndNewlines)) else {
            statusMessage = "Invalid Network Identifier (must be integer, e.g. 42)"
            appendLog(.error, statusMessage)
            return
        }

        guard UIApplication.shared.applicationState == .active else {
            statusMessage = "Start requires the app to be active."
            return
        }
        configuredNetworkID = netID
        sessionRequested = true
        createSession(networkID: netID)
    }

    private func createSession(networkID netID: Int) {
        if #available(iOS 26.0, *) {
            let session = NISession()
            sessionAuditIdentity = callbackAudit.attach(session)
            session.delegateQueue = niDelegateQueue
            session.delegate = self
            let attached = session.delegate === self
            auditLogger.notice("attach session=\(self.sessionAuditIdentity, privacy: .public) delegateMatches=\(attached) queue=DLTDOAReceiver.NISessionDelegate")
            appendLog(.info, "Audit attach session=\(sessionAuditIdentity), delegateMatches=\(attached), explicit serial queue")
            self.niSession = session

            let config: NIDLTDOAConfiguration
            if #available(iOS 27.0, *) {
                config = NIDLTDOAConfiguration(networkIdentifier: netID)
                appendLog(.info, "iOS 27+: DL-TDoA requires no entitlement (Apple documentation).")
            } else {
                config = NIDLTDOAConfiguration(networkIdentifier: netID)
                appendLog(.warning, "iOS 26: verify Apple DL-TDoA entitlement; BLE discovery is the default.")
            }
            appendLog(.info, "Requesting DL-TDoA NISession (networkID=\(netID), discovery=BLE)")

            appendLog(.info, "Before run: appState=\(applicationStateText), location=\(locationStatusText)")
            runStartedAt = Date()
            runNetworkID = String(netID)
            timeoutReportCaptured = false
            sessionStartedAt = ProcessInfo.processInfo.systemUptime
            clearMeasurements()
            niState = "Requested (not proof of UWB reception)"
            startWatchdog()
            lifecycleState = "Requested"
            auditLogger.notice("run requested session=\(self.sessionAuditIdentity, privacy: .public)")
            session.run(config)
            auditLogger.notice("run returned session=\(self.sessionAuditIdentity, privacy: .public); not proof of reception")
            isRunning = true
            statusMessage = "Session requested (Network ID: \(netID)) - waiting for DL-TDoA measurements"
        }
    }

    private func startWatchdog() {
        watchdog?.cancel()
        watchdog = Task { @MainActor [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    guard !Task.isCancelled, let self else { return }
                    self.rawDelegateEntryCount = self.callbackAudit.count()
                    let elapsed = self.sessionStartedAt.map { ProcessInfo.processInfo.systemUptime - $0 } ?? 0
                    if let last = self.lastCallbackAt {
                        self.receiveStatus = String(format: "Last callback %.0f s ago", Date().timeIntervalSince(last))
                    } else {
                        self.receiveStatus = String(format: "Waiting %.0f s; no NI callback", elapsed)
                        if elapsed >= 10 && !self.timeoutReportCaptured {
                            self.timeoutReportCaptured = true
                            self.appendLog(.warning, "10 s without didUpdateDLTDOA: solver has not received data. Check NI/UWB discovery and synchronization.")
                            self.captureDiagnosticReport("10 s without NI callback (not a nearbyd timeout verdict)")
                        }
                    }
                }
            }
    }

    private func resumeIfReady() {
        guard sessionRequested, pendingResume, !suspended,
              UIApplication.shared.applicationState == .active,
              let netID = configuredNetworkID else { return }
        pendingResume = false // consume before creating; duplicate notifications cannot restart
        lifecycleState = "Restarting"
        niState = "Restarting after suspension"
        appendLog(.info, "Restarting suspended lifecycle with retained networkID=\(netID)")
        let oldSession = niSession
        niSession = nil // reject queued callbacks before invalidation
        appendLog(.info, "Audit invalidate old suspended session=\(sessionAuditIdentity)")
        oldSession?.invalidate()
        createSession(networkID: netID)
    }

    func stopSession() {
        sessionRequested = false
        suspended = false
        pendingResume = false
        configuredNetworkID = nil
        lifecycleState = "Stopped"
        sessionStartedAt = nil
        statusMessage = "Stopped"
        watchdog?.cancel()
        watchdog = nil
        pendingStartAfterAuth = false
        niState = "Stopped"
        if niSession != nil {
            auditLogger.notice("invalidate requested session=\(self.sessionAuditIdentity, privacy: .public)")
            appendLog(.warning, "Audit invalidate requested session=\(sessionAuditIdentity)")
            let oldSession = niSession
            niSession = nil
            oldSession?.invalidate()
            appendLog(.warning, "NISession invalidated by user.")
        }
        isRunning = false
        if statusMessage.hasPrefix("Running") || statusMessage.hasPrefix("Session requested") {
            statusMessage = "Stopped"
        }
    }

    func clearTrail() {
        positionTrail.removeAll()
    }

    func clearMeasurements() {
        observationsByAddress.removeAll()
        solvedPosition = nil
        smoothedPosition = nil
        positionTrail.removeAll()
        recentCallbackTimes.removeAll()
        updateRateHz = 0.0
        totalMeasurementsReceived = 0
        callbackCount = 0
        emptyCallbackCount = 0
        lastCallbackAt = nil
        lastPacketLogTime = .distantPast
        receiveStatus = "No callback yet"
        solverState = "Waiting for measurements"
        appendLog(.info, "Cleared anchor measurements.")
    }

    func clearLogs() {
        logs.removeAll()
        diagnosticLogLines.removeAll()
    }

    func copyLogsToClipboard() {
        let text = logs.map(\.formattedLine).joined(separator: "\n")
        UIPasteboard.general.string = text
        appendLog(.info, "Copied \(logs.count) log lines to clipboard.")
    }

    private func updateLocationStatus(_ status: CLAuthorizationStatus) {
        switch status {
        case .notDetermined:
            locationStatusText = "Not Determined"
            isAuthorizedForLocation = false
        case .restricted:
            locationStatusText = "Restricted"
            isAuthorizedForLocation = false
        case .denied:
            locationStatusText = "Denied"
            isAuthorizedForLocation = false
        case .authorizedWhenInUse:
            locationStatusText = "Authorized (When In Use)"
            isAuthorizedForLocation = true
        case .authorizedAlways:
            locationStatusText = "Authorized (Always)"
            isAuthorizedForLocation = true
        @unknown default:
            locationStatusText = "Unknown (\(status.rawValue))"
            isAuthorizedForLocation = false
        }
    }

    private func appendLog(_ level: LogLevel, _ message: String) {
        let entry = LogEntry(timestamp: Date(), level: level, message: message)
        diagnosticLogLines.append("\(ISO8601DateFormatter().string(from: entry.timestamp)) [\(level.rawValue)] \(message)")
        logs.insert(entry, at: 0)
        if logs.count > 200 {
            logs.removeLast(logs.count - 200)
        }
    }
}

extension DLTDOAManager: CLLocationManagerDelegate {
    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        Task { @MainActor in
            self.updateLocationStatus(status)
            self.appendLog(self.isAuthorizedForLocation ? .success : .warning,
                           "Location authorization: \(self.locationStatusText)")
            if self.pendingStartAfterAuth {
                self.pendingStartAfterAuth = false
                self.sessionRequested = false
                self.lifecycleState = "Idle"
                if self.isAuthorizedForLocation {
                    self.startSession()
                } else {
                    self.statusMessage = "Location authorization required for DL-TDoA."
                }
            }
        }
    }
}

extension DLTDOAManager: NISessionDelegate {
    @available(iOS 26.0, *)
    nonisolated func session(_ session: NISession, didUpdateDLTDOA measurements: [NIDLTDOAMeasurement]) {
        // FIRST: instrument before parsing, Task hop, filtering, or UI toggles.
        let audit = callbackAudit.enter(session)
        auditLogger.notice("raw didUpdateDLTDOA entry=\(audit.count) session=\(audit.identity, privacy: .public) measurements=\(measurements.count) mainThread=\(Thread.isMainThread)")
        let now = Date()
        let parsed: [AnchorObservation] = measurements.map { m in
            let typeDesc: String
            switch m.measurementType {
            case .poll: typeDesc = "poll"
            case .response: typeDesc = "response"
            case .final: typeDesc = "final"
            @unknown default: typeDesc = "unknown(\(m.measurementType.rawValue))"
            }

            let isRel = (m.coordinatesType == .relative)
            return AnchorObservation(
                address: m.address,
                clusterInitiatorAddress: nil,
                position2D: SIMD2<Double>(m.coordinates.x, m.coordinates.y),
                position3D: m.coordinates,
                isRelative: isRel,
                receiveTime: m.receiveTime,
                transmitTime: m.transmitTime,
                signalStrength: m.signalStrength,
                measurementTypeDescription: typeDesc,
                updatedAt: now
            )
        }

        Task { @MainActor in
            self.rawDelegateEntryCount = self.callbackAudit.count()
            guard self.niSession === session, self.sessionRequested, !self.suspended, !self.pendingResume else {
                self.rejectedDelegateEntryCount += 1
                self.auditLogger.notice("rejected stale or paused callback session=\(audit.identity, privacy: .public)")
                self.appendLog(.warning, "Rejected stale or paused-session callback \(audit.identity)")
                return
            }
            self.acceptedDelegateEntryCount += 1
            self.auditLogger.notice("accepted callback session=\(audit.identity, privacy: .public)")
            self.callbackCount += 1
            self.lastCallbackAt = now
            self.lifecycleState = "Receiving"
            self.niState = "Callback received"
            self.receiveStatus = "Callback: \(parsed.count) measurements"
            if parsed.isEmpty { self.emptyCallbackCount += 1 }
            self.appendLog(.info, "didUpdateDLTDOA #\(self.callbackCount): count=\(parsed.count)")
            self.totalMeasurementsReceived += parsed.count
            for obs in parsed {
                self.observationsByAddress[obs.address] = obs
            }
            let allObs = Array(self.observationsByAddress.values)
            let prevEstimate = self.smoothedPosition.map { SIMD2<Double>($0.x, $0.y) }
            let rawSolved = DLTDOASolver.solve2D(observations: allObs, initialGuess: prevEstimate)
            self.solvedPosition = rawSolved

            if let raw = rawSolved {
                let alpha = 0.35
                let nextPos: SolvedPosition
                if let prev = self.smoothedPosition,
                   now.timeIntervalSince(prev.timestamp) <= 2.5,
                   hypot(raw.x - prev.x, raw.y - prev.y) <= 4.0 {
                    nextPos = SolvedPosition(
                        x: prev.x + alpha * (raw.x - prev.x),
                        y: prev.y + alpha * (raw.y - prev.y),
                        residualMeters: prev.residualMeters + alpha * (raw.residualMeters - prev.residualMeters),
                        anchorCount: raw.anchorCount,
                        referenceAnchorAddress: raw.referenceAnchorAddress,
                        timestamp: raw.timestamp
                    )
                } else {
                    nextPos = raw
                }
                self.smoothedPosition = nextPos
                let pt = SIMD2<Double>(nextPos.x, nextPos.y)
                if let lastPt = self.positionTrail.last {
                    if hypot(pt.x - lastPt.x, pt.y - lastPt.y) >= 0.04 {
                        self.positionTrail.append(pt)
                        if self.positionTrail.count > 60 {
                            self.positionTrail.removeFirst(self.positionTrail.count - 60)
                        }
                    }
                } else {
                    self.positionTrail.append(pt)
                }
            }

            self.recentCallbackTimes.append(now)
            self.recentCallbackTimes.removeAll { now.timeIntervalSince($0) > 3.0 }
            if self.recentCallbackTimes.count >= 2,
               let first = self.recentCallbackTimes.first,
               now.timeIntervalSince(first) > 0.05 {
                self.updateRateHz = Double(self.recentCallbackTimes.count - 1) / now.timeIntervalSince(first)
            }

            self.solverState = rawSolved == nil
                ? "No solution (\(allObs.count) anchors); raw measurements retained"
                : "Position solved"
            self.statusMessage = "Receiving DL-TDoA (\(allObs.count) anchors, \(self.totalMeasurementsReceived) msgs)"

            if self.logRawPackets && now.timeIntervalSince(self.lastPacketLogTime) >= 0.5 {
                self.lastPacketLogTime = now
                let summary = parsed.map {
                    String(format: "0x%04X(%@, %.1fdBm, dt=%.6fs)",
                           $0.address, $0.measurementTypeDescription, $0.signalStrength, $0.elapsedTime)
                }.joined(separator: " | ")
                self.appendLog(.packet, "Rx \(parsed.count): \(summary)")
            }
        }
    }

    nonisolated func session(_ session: NISession, didInvalidateWith error: Error) {
        auditLogger.notice("delegate didInvalidateWith entered code=\((error as NSError).code)")
        let nsErr = error as NSError
        let message = "\(error.localizedDescription) [\(nsErr.domain):\(nsErr.code)]"
        Task { @MainActor in
            guard self.niSession === session else {
                self.appendLog(.info, "Ignored invalidation from previous session: \(message)")
                return
            }
            let elapsed = self.sessionStartedAt.map { ProcessInfo.processInfo.systemUptime - $0 } ?? 0
            self.appendLog(.error, "Invalidation context: appState=\(self.applicationStateText), elapsed=\(String(format: "%.3f", elapsed))s, userInfo=\(nsErr.userInfo)")
            self.watchdog?.cancel()
            self.watchdog = nil
            self.niState = "Invalidated: \(message)"
            self.sessionStartedAt = nil
            self.isRunning = false
            self.sessionRequested = false
            self.suspended = false
            self.pendingResume = false
            self.configuredNetworkID = nil
            self.lifecycleState = "Invalidated"
            self.niSession = nil
            self.statusMessage = "Session invalidated: \(error.localizedDescription)"
            self.appendLog(.error, "didInvalidateWith: \(message)")
            self.captureDiagnosticReport("Session invalidated")
        }
    }

    nonisolated func sessionWasSuspended(_ session: NISession) {
        Task { @MainActor in
            guard self.niSession === session else { return }
            guard self.sessionRequested else { return }
            self.suspended = true
            self.pendingResume = false
            self.isRunning = false
            self.lifecycleState = "Suspended"
            self.watchdog?.cancel()
            self.watchdog = nil
            self.sessionStartedAt = nil
            self.receiveStatus = "Paused while suspended"
            self.niState = "Suspended"
            self.statusMessage = "Session suspended"
            self.appendLog(.warning, "Session suspended by system.")
        }
    }

    nonisolated func sessionSuspensionEnded(_ session: NISession) {
        Task { @MainActor in
            guard self.niSession === session else { return }
            guard self.sessionRequested, self.suspended else { return }
            self.suspended = false
            self.pendingResume = true
            self.lifecycleState = "Resume pending"
            self.niState = "Resume pending (requires active app)"
            self.statusMessage = "Suspension ended; waiting for active app to restart"
            self.appendLog(.info, "Session suspension ended; appState=\(self.applicationStateText), resume pending")
            self.resumeIfReady()
        }
    }
}
