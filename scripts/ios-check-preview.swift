// Reject blank launch frames even when the status bar and home indicator
// are already visible. Runs on the Mac host, never in the shipped app.
import Foundation
import CoreGraphics
import ImageIO

guard CommandLine.arguments.count == 2,
      let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: CommandLine.arguments[1]) as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { exit(2) }
let width = 180, height = 390
guard let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                              bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
                              bitmapInfo: CGImageAlphaInfo.none.rawValue) else { exit(2) }
context.interpolationQuality = .medium
context.draw(image, in: CGRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height)))
guard let data = context.data else { exit(2) }
let pixels = UnsafeBufferPointer(start: data.assumingMemoryBound(to: UInt8.self), count: width * height)
let content = pixels[(height / 10 * width)..<((height - height / 10) * width)]
guard let darkest = content.min(), let brightest = content.max(), brightest - darkest >= 48 else { exit(1) }
withExtendedLifetime(context) {}
