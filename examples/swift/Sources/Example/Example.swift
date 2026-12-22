import NIOHTTPCompression

// NIOHTTPRequestDecompressor came in swift-nio-extras 1.3.0, but Package.swift allows 1.0.0.
public func makeHandler() -> NIOHTTPRequestDecompressor {
    NIOHTTPRequestDecompressor(limit: .none)
}
