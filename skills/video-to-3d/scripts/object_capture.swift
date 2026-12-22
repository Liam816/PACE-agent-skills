import CoreVideo
import Foundation
import RealityKit

// swiftc -O -parse-as-library object_capture.swift -o object_capture
private struct CaptureError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

private func log(_ message: String) {
    FileHandle.standardOutput.write(Data((message + "\n").utf8))
}

private struct Inputs {
    let folder: URL
    let photos: [URL]
    let masks: URL?
    let depths: URL?

    init(in root: URL) throws {
        let files = FileManager.default
        let cache = root.appendingPathComponent("cache")
        folder = cache.appendingPathComponent("input")
        func directory(_ name: String) throws -> URL? {
            let url = cache.appendingPathComponent(name)
            var isDirectory: ObjCBool = false
            guard files.fileExists(atPath: url.path, isDirectory: &isDirectory) else { return nil }
            guard isDirectory.boolValue else { throw CaptureError("Expected a directory at \(url.path)") }
            return url
        }
        guard try directory("input") != nil else { throw CaptureError("Missing cache/input/") }
        masks = try directory("masks")
        depths = try directory("depth")
        if depths != nil && masks == nil {
            throw CaptureError("cache/depth/ requires matching masks in cache/masks/")
        }
        let urls = try files.contentsOfDirectory(at: folder, includingPropertiesForKeys: [.isRegularFileKey],
                                                options: .skipsHiddenFiles)
        guard !urls.isEmpty else { throw CaptureError("No photos in cache/input/") }
        var ordered: [Int: URL] = [:]
        for url in urls {
            let stem = url.deletingPathExtension().lastPathComponent
            guard ["jpg", "png"].contains(url.pathExtension.lowercased()),
                  stem.utf8.allSatisfy({ (48...57).contains($0) }), let number = Int(stem),
                  try url.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true else {
                throw CaptureError("Expected a numbered JPG or PNG, found \(url.lastPathComponent)")
            }
            guard ordered[number] == nil else { throw CaptureError("Duplicate frame number \(number)") }
            ordered[number] = url
        }
        photos = ordered.sorted { $0.key < $1.key }.map(\.value)
    }

    // This helper expects uncompressed, tightly packed rows with no image header.
    static func map(_ url: URL, width: Int, height: Int, depth: Bool) throws -> CVPixelBuffer {
        guard FileManager.default.fileExists(atPath: url.path) else {
            throw CaptureError("Missing \(url.path)")
        }
        let data = try Data(contentsOf: url, options: .mappedIfSafe)
        let line = width * (depth ? MemoryLayout<Float>.size : 1)
        guard data.count == line * height else {
            throw CaptureError("\(url.lastPathComponent) has \(data.count) bytes, expected \(line * height) for \(width) × \(height)")
        }
        let format = depth ? kCVPixelFormatType_DepthFloat32 : kCVPixelFormatType_OneComponent8
        var pixelBuffer: CVPixelBuffer?
        guard CVPixelBufferCreate(nil, width, height, format, nil, &pixelBuffer) == kCVReturnSuccess,
              let pixelBuffer, CVPixelBufferLockBaseAddress(pixelBuffer, []) == kCVReturnSuccess else {
            throw CaptureError("Cannot create pixel buffer for \(url.lastPathComponent)")
        }
        defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, []) }
        let stride = CVPixelBufferGetBytesPerRow(pixelBuffer)
        guard let destination = CVPixelBufferGetBaseAddress(pixelBuffer), stride >= line else {
            throw CaptureError("Invalid pixel buffer for \(url.lastPathComponent)")
        }
        try data.withUnsafeBytes { bytes in
            guard let source = bytes.baseAddress else { throw CaptureError("Empty \(url.lastPathComponent)") }
            if depth {
                var positive = false
                for offset in Swift.stride(from: 0, to: bytes.count, by: MemoryLayout<Float>.size) {
                    let d = bytes.loadUnaligned(fromByteOffset: offset, as: Float.self)
                    guard d.isFinite && d >= 0 else {
                        throw CaptureError("Invalid depth in \(url.lastPathComponent) at byte \(offset)")
                    }
                    if d > 0 { positive = true }
                }
                guard positive else { throw CaptureError("No positive depths in \(url.lastPathComponent)") }
            } else if !bytes.contains(where: { $0 > 0 }) {
                throw CaptureError("Empty foreground in \(url.lastPathComponent)")
            }
            for y in 0..<height {
                memcpy(destination.advanced(by: y * stride), source.advanced(by: y * line), line)
            }
        }
        return pixelBuffer
    }

    func sample(_ id: Int) throws -> PhotogrammetrySample {
        try autoreleasepool {
            let url = photos[id]
            let original: PhotogrammetrySample
            do { original = try PhotogrammetrySample(contentsOf: url) }
            catch { throw CaptureError("Cannot decode \(url.lastPathComponent) — \(error)") }
            guard let masks else { return original }
            let stem = url.deletingPathExtension().lastPathComponent
            let image = original.image
            let width = CVPixelBufferGetWidth(image), height = CVPixelBufferGetHeight(image)
            var result = PhotogrammetrySample(id: id, image: image)
            result.metadata = original.metadata
            result.objectMask = try Self.map(masks.appendingPathComponent(stem + ".mask"),
                                             width: width, height: height, depth: false)
            if let depths {
                result.depthDataMap = try Self.map(depths.appendingPathComponent(stem + ".bin"),
                                                    width: width, height: height, depth: true)
            }
            return result
        }
    }
}

@main
struct ObjectCapture {
    static let help = """
    Usage: object_capture [medium|full|raw|custom]   (default medium)
           object_capture --check                   Check platform support only
           object_capture --validate                Decode each input without reconstruction
           object_capture --help
    Run in a fresh job directory with these relative paths:
      cache/input/0001.jpg   Numerically named JPG or PNG frames, preferably zero padded
      cache/masks/0001.mask  Optional raw UInt8 foreground mask, 0 background, 255 object
      cache/depth/0001.bin   Optional raw little-endian Float32 camera-axis depth in metres
    Each present auxiliary directory needs one same-sized map per frame, packed row by
    row from the top. Depth requires masks. Use zero for missing depth. Without masks
    RealityKit reads the photo directory directly. Orient all pixels before preparing maps.
    Outputs: capture.usdz and poses.csv in the job directory. Existing outputs are protected.
    """

    static func main() async {
        do { try await run() }
        catch {
            FileHandle.standardError.write(Data("object_capture failed — \(error)\n".utf8))
            exit(1)
        }
    }

    static func run() async throws {
        let args = Array(CommandLine.arguments.dropFirst())
        if args == ["--help"] || args == ["-h"] { log(help); return }
        if args == ["--check"] {
            let supported = PhotogrammetrySession.isSupported
            log("PhotogrammetrySession.isSupported = \(supported)")
            if !supported { exit(2) }
            return
        }
        let root = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
        if args == ["--validate"] {
            let inputs = try Inputs(in: root)
            for id in inputs.photos.indices { _ = try inputs.sample(id) }
            log("Validated \(inputs.photos.count) photos, masks=\(inputs.masks != nil), depth=\(inputs.depths != nil)")
            return
        }
        let detail: PhotogrammetrySession.Request.Detail
        switch args {
        case [], ["medium"]: detail = .medium
        case ["full"]: detail = .full
        case ["raw"]: detail = .raw
        case ["custom"]: detail = .custom
        default: throw CaptureError(help)
        }
        let output = root.appendingPathComponent("capture.usdz")
        let csv = root.appendingPathComponent("poses.csv")
        for path in [output, csv] where FileManager.default.fileExists(atPath: path.path) {
            throw CaptureError("Refusing to overwrite \(path.path). Choose a fresh job directory.")
        }
        let inputs = try Inputs(in: root)
        guard PhotogrammetrySession.isSupported else { throw CaptureError("PhotogrammetrySession unsupported") }
        var config = PhotogrammetrySession.Configuration()
        config.featureSensitivity = .high
        config.sampleOrdering = .sequential
        config.isObjectMaskingEnabled = true
        if detail == .custom {
            config.customDetailSpecification.maximumPolygonCount = 300_000
            config.customDetailSpecification.maximumTextureDimension = .fourK
            config.customDetailSpecification.outputTextureMaps = .all
            config.customDetailSpecification.textureFormat = .png
        }
        let session: PhotogrammetrySession
        if inputs.masks != nil {
            let samples = try inputs.photos.indices.map(inputs.sample)
            log("Prepared masked photos \(samples.count) Depth samples \(samples.filter { $0.depthDataMap != nil }.count)")
            session = try PhotogrammetrySession(input: samples, configuration: config)
        } else {
            session = try PhotogrammetrySession(input: inputs.folder, configuration: config)
        }
        log("Start \(Date.now.ISO8601Format()) detail \(detail) input photos \(inputs.photos.count)")
        var modelReady = false, posesReady = false
        try session.process(requests: [.modelFile(url: output, detail: detail), .poses])
        for try await message in session.outputs {
            switch message {
            case .requestComplete(_, .poses(let poses)):
                guard !poses.posesBySample.isEmpty else { throw CaptureError("No registered cameras") }
                var lines = "id,sample,x,y,z,fx,qx,qy,qz,qw\n"
                for id in poses.posesBySample.keys.sorted() {
                    guard let pose = poses.posesBySample[id] else { continue }
                    let name: String
                    if inputs.masks != nil && inputs.photos.indices.contains(id) {
                        name = inputs.photos[id].lastPathComponent
                    } else if let url = poses.urlsBySample[id] {
                        name = url.lastPathComponent
                    } else {
                        throw CaptureError("Missing photo name for camera \(id)")
                    }
                    let t = pose.translation, q = pose.rotation.vector
                    let fx = pose.intrinsics?.columns.0.x ?? 0
                    lines += "\(id),\(name),\(t.x),\(t.y),\(t.z),\(fx),\(q.x),\(q.y),\(q.z),\(q.w)\n"
                }
                try Data(lines.utf8).write(to: csv, options: .withoutOverwriting)
                posesReady = true
                log("Cameras \(poses.posesBySample.count) of \(inputs.photos.count)")
            case .requestComplete(_, .modelFile(let file)):
                modelReady = true
                log("Saved \(file.path)")
            case .requestError(_, let error): throw error
            case .requestProgressInfo(_, let info): log("Stage \(String(describing: info.processingStage))")
            case .requestProgress(_, let amount): log("Progress \(Int(amount * 100))")
            case .processingComplete:
                guard modelReady, posesReady, (try output.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0) > 0
                else { throw CaptureError("Incomplete reconstruction. Check model and poses.") }
                log("Finished \(Date.now.ISO8601Format())")
                return
            default: log(String(describing: message))
            }
        }
        throw CaptureError("Output stream ended before processing completed")
    }
}
