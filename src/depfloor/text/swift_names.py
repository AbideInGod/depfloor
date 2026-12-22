"""The public types of Swift itself, which packages may have, too."""

NAMES = frozenset(
    """
    ASCII Actor ActorID AdditiveArithmetic AncestorRepresentation Any AnyActor
    AnyBidirectionalCollection AnyClass AnyCollection AnyHashable AnyIndex AnyIterator
    AnyKeyPath AnyObject AnyRandomAccessCollection AnySequence AppKit Array
    ArrayLiteralConvertible ArraySlice AsyncCompactMapSequence AsyncDropFirstSequence
    AsyncDropWhileSequence AsyncFilterSequence AsyncFlatMapSequence AsyncIterator
    AsyncIteratorProtocol AsyncMapSequence AsyncPrefixSequence AsyncPrefixWhileSequence
    AsyncSequence AsyncStream AsyncThrowingCompactMapSequence AsyncThrowingDropWhileSequence
    AsyncThrowingFilterSequence AsyncThrowingFlatMapSequence AsyncThrowingMapSequence
    AsyncThrowingPrefixWhileSequence AsyncThrowingStream Atomic AtomicLazyReference
    AtomicLoadOrdering AtomicOptionalRepresentable AtomicOptionalRepresentation
    AtomicRepresentable AtomicRepresentation AtomicStoreOrdering AtomicUpdateOrdering
    AutoreleasingUnsafeMutablePointer BidirectionalCollection BidirectionalIndexable
    BidirectionalSlice BinaryFloatingPoint BinaryInteger BitwiseCopyable Bool
    BooleanLiteralConvertible BooleanLiteralType BorrowingIterator BorrowingIteratorAdapter
    BorrowingIteratorProtocol BufferingPolicy ByteOrder CBool CChar CChar16 CChar32 CChar8
    CDouble CFloat CFloat16 CInt CInt128 CLong CLongDouble CLongLong CShort CSignedChar
    CUnsignedChar CUnsignedInt CUnsignedInt128 CUnsignedLong CUnsignedLongLong CUnsignedShort
    CVaListPointer CVarArg CWideChar CancellationError CanonicalCombiningClass CaseIterable
    Cell Change Character CharacterIterator CharacterView CheckedContinuation Child Children
    ClassMetadata Clock ClosedRange ClosedRangeIndex Codable CodeUnit CodingKey
    CodingKeyRepresentable CodingUserInfoKey Collection CollectionDifference CollectionOfOne
    Combine CommandLine Comparable ConcurrentValue ConstantVPrintFIntegerFormatting
    ConstantVPrintFInterpolation ConstantVPrintFMessage Context ContiguousArray Continuation
    ContinuationWaiter ContinuousClock ConvertibleFromBytes ConvertibleToBytes Copyable
    CountableClosedRange CountablePartialRangeFrom CountableRange CustomDebugStringConvertible
    CustomLeafReflectable CustomPlaygroundDisplayConvertible CustomPlaygroundQuickLookable
    CustomReflectable CustomStringConvertible CxxBorrowingIterator CxxConvertibleToBool
    CxxConvertibleToCollection CxxDictionary CxxIterable CxxIterator
    CxxMutableRandomAccessCollection CxxMutableSpan CxxOptional CxxPair
    CxxRandomAccessCollection CxxSequence CxxSet CxxSpan CxxUniqueSet CxxVector Data Date
    DebugDescription Decodable Decoder DecodingError DefaultBidirectionalIndices
    DefaultIndices DefaultRandomAccessIndices DefaultStringInterpolation Deinitable
    DereferenceResult Dictionary DictionaryIndex DictionaryIterator DictionaryLiteral
    DictionaryLiteralConvertible DiscardingTaskGroup Disconnected DiscontiguousSlice Dispatch
    DisplayStyle Distance DistributedActor DistributedActorCodingError DistributedActorSystem
    DistributedActorSystemError DistributedTargetInvocationDecoder
    DistributedTargetInvocationEncoder DistributedTargetInvocationResultHandler Double
    DropFirstSequence DropWhileSequence Duration DurationProtocol Element Elements
    EmbeddedDistributedTargetNotFound EmptyCollection EmptyIterator Encodable EncodedScalar
    Encoder Encoding EncodingError EnumeratedIterator EnumeratedSequence Equatable Error
    ErrorCode Escapable Event ExecuteDistributedTargetError Executor ExecutorFactory
    ExecutorJob Exponent ExpressibleByArrayLiteral ExpressibleByBooleanLiteral
    ExpressibleByDictionaryLiteral ExpressibleByExtendedGraphemeClusterLiteral
    ExpressibleByFloatLiteral ExpressibleByIntegerLiteral ExpressibleByNilLiteral
    ExpressibleByStringInterpolation ExpressibleByStringLiteral
    ExpressibleByUnicodeScalarLiteral ExtendedGraphemeClusterLiteralConvertible
    ExtendedGraphemeClusterType Failure FixedWidthInteger FlattenBidirectionalCollection
    FlattenBidirectionalCollectionIndex FlattenCollection FlattenCollectionIndex
    FlattenSequence Float Float16 Float32 Float64 Float80 FloatLiteralConvertible
    FloatLiteralType FloatingPoint FloatingPointClassification FloatingPointRoundingRule
    FloatingPointSign ForwardParser Foundation FullyInhabited GeneralCategory GlobalActor
    Group Handle Hashable Hasher HeapObject ID Identifiable ImplicitlyUnwrappedOptional Index
    IndexDistance Indexable IndexableBase IndexingIterator Indices InlineArray Instant
    InstantProtocol Int Int128 Int16 Int32 Int64 Int8 IntegerLiteralConvertible
    IntegerLiteralType InvocationDecoder InvocationEncoder Iterable Iteration Iterator
    IteratorOverOne IteratorProtocol IteratorSequence Job JobPriority JoinedIterator
    JoinedSequence Key KeyPath KeyValuePairs KeyedDecodingContainer
    KeyedDecodingContainerProtocol KeyedEncodingContainer KeyedEncodingContainerProtocol Keys
    Kind LazyBidirectionalCollection LazyCollection LazyCollectionProtocol
    LazyDropWhileBidirectionalCollection LazyDropWhileCollection LazyDropWhileIndex
    LazyDropWhileIterator LazyDropWhileSequence LazyFilterBidirectionalCollection
    LazyFilterCollection LazyFilterIndex LazyFilterIterator LazyFilterSequence
    LazyMapBidirectionalCollection LazyMapCollection LazyMapIterator
    LazyMapRandomAccessCollection LazyMapSequence LazyPrefixWhileBidirectionalCollection
    LazyPrefixWhileCollection LazyPrefixWhileIndex LazyPrefixWhileIterator
    LazyPrefixWhileSequence LazyRandomAccessCollection LazySequence LazySequenceProtocol
    LocalAllocator LocalTestingActorAddress LocalTestingActorID
    LocalTestingDistributedActorSystem LocalTestingDistributedActorSystemError
    LocalTestingInvocationDecoder LocalTestingInvocationEncoder
    LocalTestingInvocationResultHandler LosslessStringConvertible Magnitude MainActor
    MainExecutor ManagedBuffer ManagedBufferPointer MaskStorage MemoryLayout Mirror MirrorPath
    MutableBidirectionalSlice MutableCell MutableCollection MutableIndexable
    MutableRandomAccessSlice MutableRangeReplaceableBidirectionalSlice
    MutableRangeReplaceableRandomAccessSlice MutableRangeReplaceableSlice MutableRawSpan
    MutableRef MutableSlice MutableSpan Mutex Never NilLiteralConvertible Numeric NumericType
    ObjectIdentifier Observable ObservationIgnored ObservationRegistrar ObservationTracked
    ObservationTracking Observations OpaquePointer OptionSet Optional Options OutputRawSpan
    OutputSpan POSIXErrorCode ParseResult Parser PartialAsyncTask PartialKeyPath
    PartialRangeFrom PartialRangeThrough PartialRangeUpTo Pimpl PlatformExecutorFactory
    PlaygroundQuickLook Pointee PrefixSequence Priority Properties Protocol
    RandomAccessCollection RandomAccessIndexable RandomAccessSlice RandomNumberGenerator Range
    RangeExpression RangeReplaceableBidirectionalSlice RangeReplaceableCollection
    RangeReplaceableIndexable RangeReplaceableRandomAccessSlice RangeReplaceableSlice RangeSet
    Ranges RawRepresentable RawSignificand RawSpan RawValue Reason Ref
    ReferenceWritableKeyPath Regex RemoteCallArgument RemoteCallTarget Repeated Resolvable
    Result ResultHandler ReverseParser ReversedCollection ReversedIndex
    ReversedRandomAccessCollection RunLoopExecutor RuntimeFunctionCountersUpdateHandler SIMD
    SIMDMask SIMDMaskScalar SIMDScalar SIMDStorage Scalar SchedulingExecutor Self Semaphore
    Sendable SendableMetatype Sequence SerialExecutor SerializationRequirement Set SetAlgebra
    SetIndex SetIterator SignedInteger SignedNumeric SingleValueDecodingContainer
    SingleValueEncodingContainer Slice Span StaticBigInt StaticString Storage Stream1 Stream2
    StrideThrough StrideThroughIterator StrideTo StrideToIterator Strideable String
    StringInterpolationConvertible StringInterpolationProtocol StringLiteralConvertible
    StringLiteralType StringProtocol SubSequence Substring SuspendingClock Swift SwiftUI
    SystemClockID SystemRandomNumberGenerator Task TaskCancellationScope TaskExecutor
    TaskGroup TaskID TaskLocal TaskPriority Termination TextOutputStream TextOutputStreamable
    ThrowingDiscardingTaskGroup ThrowingTaskGroup Token Type UIKit UInt UInt128 UInt16 UInt32
    UInt64 UInt8 URL UTF16 UTF16View UTF32 UTF8 UTF8Span UTF8View UUID UnboundedRange
    UnboundedRange_ UnfoldFirstSequence UnfoldSequence Unicode UnicodeCodec
    UnicodeDecodingResult UnicodeScalar UnicodeScalarIndex UnicodeScalarIterator
    UnicodeScalarLiteralConvertible UnicodeScalarType UnicodeScalarView
    UnimplementedMainExecutor UnimplementedTaskExecutor UniqueArray UniqueBox
    UnkeyedDecodingContainer UnkeyedEncodingContainer Unmanaged UnownedJob
    UnownedSerialExecutor UnownedTaskExecutor Unsafe UnsafeBufferPointerIterator
    UnsafeConcurrentValue UnsafeContinuation UnsafeCurrentTask UnsafeCxxContiguousIterator
    UnsafeCxxInputIterator UnsafeCxxMutableContiguousIterator UnsafeCxxMutableInputIterator
    UnsafeCxxMutableRandomAccessIterator UnsafeCxxRandomAccessIterator UnsafeMutablePointer
    UnsafeMutableRawBufferPointerIterator UnsafeMutableRawPointer UnsafePointer
    UnsafeRawBufferPointerIterator UnsafeRawPointer UnsafeSendable UnsafeThrowingContinuation
    UnsignedInteger ValidationError Values Version Void WordPair Words WritableKeyPath
    YieldResult Zip2Iterator Zip2Sequence
    """.split()
)
