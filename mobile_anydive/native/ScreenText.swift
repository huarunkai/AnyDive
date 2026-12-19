// Local Vision worker. Only length-prefixed JPEGs on stdin and JSON lines on stdout.
import Foundation
import Vision

func readBytes(_ count: Int) -> Data? {
    var data = Data()
    while data.count < count {
        let more = FileHandle.standardInput.readData(ofLength: count - data.count)
        if more.isEmpty { return nil }
        data.append(more)
    }
    return data
}

func recognize(_ data: Data) throws -> Data {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = false
    request.minimumTextHeight = 0.008
    try VNImageRequestHandler(data: data, options: [:]).perform([request])
    var lines: [[Any]] = []
    for item in request.results ?? [] {
        guard let text = item.topCandidates(1).first else { continue }
        let box = item.boundingBox
        lines.append([text.string, box.minX, 1 - box.maxY, box.maxX, 1 - box.minY, text.confidence])
    }
    return try JSONSerialization.data(withJSONObject: lines)
}

while let header = readBytes(4) {
    let size = header.reduce(0) { ($0 << 8) | Int($1) }
    guard size > 0 && size <= 4_000_000, let data = readBytes(size) else { break }
    autoreleasepool {
        let response: Data
        do { response = try recognize(data) }
        catch {
            let failure = error as NSError
            FileHandle.standardError.write(Data("\(failure.domain) \(failure.code)\n".utf8))
            response = Data("null".utf8)
        }
        FileHandle.standardOutput.write(response + Data([10]))
    }
}
