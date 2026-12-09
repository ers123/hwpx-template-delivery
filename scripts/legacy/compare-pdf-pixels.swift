import CoreGraphics
import Foundation

let scale: CGFloat = 2 // PDF points are 1/72 inch. Two pixels per point is 144 dpi.

enum ComparisonError: LocalizedError {
    case invalidInput(String)

    var errorDescription: String? {
        switch self {
        case .invalidInput(let message): return message
        }
    }
}

func openPDF(_ path: String) throws -> CGPDFDocument {
    guard let pdf = CGPDFDocument(URL(fileURLWithPath: path) as CFURL),
          pdf.isUnlocked else {
        throw ComparisonError.invalidInput("Cannot open PDF: \(path)")
    }
    return pdf
}

func render(_ page: CGPDFPage, width: Int, height: Int) throws -> CGContext {
    guard let colorSpace = CGColorSpace(name: CGColorSpace.sRGB),
          let context = CGContext(
            data: nil, width: width, height: height, bitsPerComponent: 8,
            bytesPerRow: width * 4, space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
          ) else {
        throw ComparisonError.invalidInput("Cannot allocate the sRGB bitmap.")
    }

    context.setFillColor(gray: 1, alpha: 1)
    context.fill(CGRect(x: 0, y: 0, width: width, height: height))
    context.scaleBy(x: scale, y: scale)
    context.drawPDFPage(page)
    return context
}

func countDifferences(_ first: CGContext, _ second: CGContext) throws -> Int {
    guard let firstData = first.data, let secondData = second.data else {
        throw ComparisonError.invalidInput("Cannot read the rendered bitmaps.")
    }

    let count = first.bytesPerRow * first.height
    let lhs = firstData.bindMemory(to: UInt8.self, capacity: count)
    let rhs = secondData.bindMemory(to: UInt8.self, capacity: count)
    var differences = 0
    for pixel in stride(from: 0, to: count, by: 4) {
        if lhs[pixel] != rhs[pixel] ||
            lhs[pixel + 1] != rhs[pixel + 1] ||
            lhs[pixel + 2] != rhs[pixel + 2] {
            differences += 1
        }
    }
    return differences
}

func run() throws -> Int32 {
    let args = CommandLine.arguments
    guard args.count == 3 else {
        throw ComparisonError.invalidInput("Usage: swift compare-pdf-pixels.swift ORIGINAL.pdf HANCOM-REPRINT.pdf")
    }

    let original = try openPDF(args[1])
    let reprint = try openPDF(args[2])
    let expectedPages = original.numberOfPages
    guard expectedPages > 0 && reprint.numberOfPages == expectedPages else {
        throw ComparisonError.invalidInput(
            "Expected equal nonzero page counts. Found \(expectedPages) and \(reprint.numberOfPages) pages."
        )
    }

    print("page,width_px,height_px,different_rgb_pixels")
    var matches = true
    for pageNumber in 1...expectedPages {
        guard let firstPage = original.page(at: pageNumber), let secondPage = reprint.page(at: pageNumber) else {
            throw ComparisonError.invalidInput("Cannot read page \(pageNumber).")
        }
        let box = firstPage.getBoxRect(.mediaBox)
        guard box == secondPage.getBoxRect(.mediaBox),
              firstPage.rotationAngle == secondPage.rotationAngle else {
            throw ComparisonError.invalidInput("Page \(pageNumber) has a different MediaBox or rotation.")
        }
        guard box.width > 0, box.height > 0, box.width <= 4096, box.height <= 4096 else {
            throw ComparisonError.invalidInput("Page \(pageNumber) has unsupported dimensions.")
        }

        let width = Int(ceil(box.width * scale))
        let height = Int(ceil(box.height * scale))
        let first = try render(firstPage, width: width, height: height)
        let second = try render(secondPage, width: width, height: height)
        let differences = try countDifferences(first, second)
        print("\(pageNumber),\(width),\(height),\(differences)")
        matches = matches && differences == 0
    }
    return matches ? 0 : 1
}

do {
    exit(try run())
} catch {
    FileHandle.standardError.write(Data("Error: \(error.localizedDescription)\n".utf8))
    exit(2)
}
