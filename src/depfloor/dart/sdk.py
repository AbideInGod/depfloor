"""The names that the libraries of the Dart SDK provide, as of Dart 3.14."""

from __future__ import annotations

LIBRARIES = {
    "core": """
        ArgumentError AssertionError BigInt Comparable Comparator
        ConcurrentModificationError DateTime DateTimeCopyWith Deprecated Duration Enum
        EnumByName EnumName Error Exception Expando Finalizer FormatException Function
        Future FutureExtensions FutureIterable FutureRecord2 FutureRecord3 FutureRecord4
        FutureRecord5 FutureRecord6 FutureRecord7 FutureRecord8 FutureRecord9 IndexError
        IntegerDivisionByZeroException Invocation Iterable IterableExtensions Iterator List
        Map MapEntry Match NoSuchMethodError Null NullableIterableExtensions Object
        OutOfMemoryError ParallelWaitError Pattern RangeError Record RegExp RegExpMatch
        RuneIterator Runes Set Sink StackOverflowError StackTrace StateError Stopwatch
        Stream String StringBuffer StringSink Symbol Type TypeError UnimplementedError
        UnsupportedError Uri UriData WeakReference bool deprecated double identical
        identityHashCode int num override pragma print
    """,
    "async": """
        AsyncError Completer ControllerCallback ControllerCancelCallback
        CreatePeriodicTimerHandler CreateTimerHandler DeferredLoadException
        ErrorCallbackHandler EventSink ForkHandler Future FutureExtensions FutureIterable
        FutureOr FutureRecord2 FutureRecord3 FutureRecord4 FutureRecord5 FutureRecord6
        FutureRecord7 FutureRecord8 FutureRecord9 HandleUncaughtErrorHandler
        MultiStreamController ParallelWaitError PrintHandler RegisterBinaryCallbackHandler
        RegisterCallbackHandler RegisterUnaryCallbackHandler RunBinaryHandler RunHandler
        RunUnaryHandler ScheduleMicrotaskHandler Stream StreamConsumer StreamController
        StreamIterator StreamSink StreamSubscription StreamTransformer StreamTransformerBase
        StreamView SynchronousStreamController TimeoutException Timer Zone
        ZoneBinaryCallback ZoneCallback ZoneDelegate ZoneSpecification ZoneUnaryCallback
        runZoned runZonedGuarded scheduleMicrotask unawaited
    """,
    "collection": """
        DoubleLinkedQueue DoubleLinkedQueueEntry HasNextIterator HashMap HashSet
        IterableBase IterableExtensions IterableMixin LinkedHashMap LinkedHashSet LinkedList
        LinkedListEntry ListBase ListMixin ListQueue MapBase MapMixin MapView
        NullableIterableExtensions Queue SetBase SetMixin SplayTreeMap SplayTreeSet
        UnmodifiableListView UnmodifiableMapBase UnmodifiableMapView UnmodifiableSetView
    """,
    "convert": """
        AsciiCodec AsciiDecoder AsciiEncoder Base64Codec Base64Decoder Base64Encoder
        ByteConversionSink ByteConversionSinkBase ChunkedConversionSink ClosableStringSink
        Codec Converter Encoding HtmlEscape HtmlEscapeMode JsonCodec JsonCyclicError
        JsonDecoder JsonEncoder JsonUnsupportedObjectError JsonUtf8Encoder Latin1Codec
        Latin1Decoder Latin1Encoder LineSplitter StringConversionSink
        StringConversionSinkBase StringConversionSinkMixin Utf8Codec Utf8Decoder Utf8Encoder
        ascii base64 base64Decode base64Encode base64Url base64UrlEncode htmlEscape json
        jsonDecode jsonEncode latin1 unicodeBomCharacterRune unicodeReplacementCharacterRune
        utf8
    """,
    "developer": """
        CreationLocation Flow NativeRuntime Service ServiceExtensionHandler
        ServiceExtensionResponse ServiceProtocolInfo Timeline TimelineAsyncFunction
        TimelineRecorder TimelineStream TimelineSyncFunction TimelineTask UserTag
        addHttpClientProfilingData debugger extensionStreamHasListener getCurrentTag
        getHttpClientProfilingData inspect log postEvent reachabilityBarrier
        registerExtension
    """,
    "ffi": """
        Abi AbiSpecificInteger AbiSpecificIntegerArray AbiSpecificIntegerMapping
        AbiSpecificIntegerPointer Allocator AllocatorAlloc Array ArrayAddress ArrayArray
        Bool BoolAddress BoolArray BoolPointer Char DartRepresentationOf Dart_CObject
        Dart_NativeMessageHandler DefaultAsset Double DoubleAddress DoubleArray
        DoublePointer DynamicLibrary DynamicLibraryExtension Finalizable Float
        Float32ListAddress Float64ListAddress FloatArray FloatPointer Handle Int Int16
        Int16Array Int16ListAddress Int16Pointer Int32 Int32Array Int32ListAddress
        Int32Pointer Int64 Int64Array Int64ListAddress Int64Pointer Int8 Int8Array
        Int8ListAddress Int8Pointer IntAddress IntPtr Long LongLong Native NativeApi
        NativeCallable NativeFinalizer NativeFinalizerFunction NativeFunction
        NativeFunctionPointer NativePort NativeType Opaque Packed Pointer PointerArray
        PointerPointer Short SignedChar Size SizedNativeType Struct StructAddress
        StructArray StructPointer Uint16 Uint16Array Uint16ListAddress Uint16Pointer Uint32
        Uint32Array Uint32ListAddress Uint32Pointer Uint64 Uint64Array Uint64ListAddress
        Uint64Pointer Uint8 Uint8Array Uint8ListAddress Uint8Pointer UintPtr Union
        UnionAddress UnionArray UnionPointer UnsignedChar UnsignedInt UnsignedLong
        UnsignedLongLong UnsignedShort VarArgs Void WChar nullptr sizeOf
    """,
    "io": """
        BadCertificateCallback BytesBuilder CertificateException CompressionOptions
        ConnectionTask ContentType Cookie Datagram Directory File FileLock FileMode FileStat
        FileSystemCreateEvent FileSystemDeleteEvent FileSystemEntity FileSystemEntityType
        FileSystemEvent FileSystemException FileSystemModifyEvent FileSystemMoveEvent
        GZipCodec HandshakeException HeaderValue HttpClient HttpClientBasicCredentials
        HttpClientBearerCredentials HttpClientCredentials HttpClientDigestCredentials
        HttpClientRequest HttpClientResponse HttpClientResponseCompressionState
        HttpConnectionInfo HttpConnectionsInfo HttpDate HttpException HttpHeaders
        HttpOverrides HttpRequest HttpResponse HttpServer HttpSession HttpStatus IOException
        IOOverrides IOSink InterfaceAddress InternetAddress InternetAddressType Link
        NetworkInterface OSError PathAccessException PathExistsException
        PathNotFoundException Pipe Platform Process ProcessException ProcessInfo
        ProcessResult ProcessSignal ProcessStartMode RandomAccessFile RawDatagramSocket
        RawSecureServerSocket RawSecureSocket RawServerSocket RawSocket RawSocketEvent
        RawSocketOption RawSynchronousSocket RawZLibFilter ReadPipe RedirectException
        RedirectInfo ResourceHandle SameSite SecureServerSocket SecureSocket SecurityContext
        ServerSocket SignalException Socket SocketControlMessage SocketDirection
        SocketException SocketMessage SocketOption Stdin StdinException StdioType Stdout
        StdoutException SystemEncoding TlsException TlsProtocolVersion WebSocket
        WebSocketException WebSocketStatus WebSocketTransformer WritePipe X509Certificate
        ZLibCodec ZLibDecoder ZLibEncoder ZLibOption exit exitCode gzip pid sleep stderr
        stdin stdioType stdout systemEncoding zlib
    """,
    "isolate": """
        Capability Isolate IsolateSpawnException RawReceivePort ReceivePort RemoteError
        SendPort TransferableTypedData
    """,
    "js_interop": """
        BoolToJSBoolean ByteBufferToJSArrayBuffer ByteDataToJSDataView DoubleToJSNumber
        ExternalDartReference ExternalDartReferenceToObject Float32ListToJSFloat32Array
        Float64ListToJSFloat64Array FunctionToJSExportedDartFunction
        FunctionToJSExportedDartFunctionCaptureThisVarArgs
        FunctionToJSExportedDartFunctionVarArgs FutureOfJSAnyToJSPromise
        FutureOfVoidToJSPromise FutureOrToJSAny FutureOrToNullableJSAny
        Int16ListToJSInt16Array Int32ListToJSInt32Array Int8ListToJSInt8Array
        IterableToJSIterable IteratorToJSIterator JS JSAny JSAnyOperatorExtension
        JSAnyToFutureOr JSAnyUtilityExtension JSArray JSArrayBuffer
        JSArrayBufferToByteBuffer JSArrayOfJSBooleanToList JSArrayOfJSNumberToList
        JSArrayOfJSStringToList JSArrayOfNullableJSBooleanToList
        JSArrayOfNullableJSNumberToList JSArrayOfNullableJSStringToList JSArrayToList
        JSBigInt JSBoolean JSBooleanToBool JSBoxedDartObject JSBoxedDartObjectToObject
        JSDataView JSDataViewToByteData JSExport JSExportedDartFunction
        JSExportedDartFunctionToFunction JSFloat32Array JSFloat32ArrayToFloat32List
        JSFloat64Array JSFloat64ArrayToFloat64List JSFunction JSFunctionUtilExtension
        JSInt16Array JSInt16ArrayToInt16List JSInt32Array JSInt32ArrayToInt32List
        JSInt8Array JSInt8ArrayToInt8List JSIterable JSIterableProtocol JSIterableToIterable
        JSIterator JSIteratorProtocol JSIteratorResult JSIteratorToIterator JSNumber
        JSNumberToNumber JSObject JSPromise JSPromiseToFuture JSString JSStringToString
        JSSymbol JSTypedArray JSUint16Array JSUint16ArrayToUint16List JSUint32Array
        JSUint32ArrayToUint32List JSUint8Array JSUint8ArrayToUint8List JSUint8ClampedArray
        JSUint8ClampedArrayToUint8ClampedList JSVoid ListOfBoolToJSArray
        ListOfNullableBoolToJSArray ListOfNullableNumberToJSArray
        ListOfNullableStringToJSArray ListOfNumberToJSArray ListOfStringToJSArray
        ListToJSArray NullRejectionException NullableObjectUtilExtension
        NullableUndefineableJSAnyExtension NumToJSExtension ObjectToExternalDartReference
        ObjectToJSBoxedDartObject StringToJSString Uint16ListToJSUint16Array
        Uint32ListToJSUint32Array Uint8ClampedListToJSUint8ClampedArray
        Uint8ListToJSUint8Array anonymous createJSInteropWrapper globalContext importModule
        jsIdentical staticInterop
    """,
    "js_interop_unsafe": """
        JSFunctionUnsafeUtilExtension JSObjectUnsafeUtilExtension
    """,
    "math": """
        MutableRectangle Point Random Rectangle acos asin atan atan2 cos e exp ln10 ln2 log
        log10e log2e max min pi pow sin sqrt sqrt1_2 sqrt2 tan
    """,
    "typed_data": """
        ByteBuffer ByteData ByteDataComparison BytesBuilder Endian Float32List Float32x4
        Float32x4List Float64List Float64x2 Float64x2List Int16List Int16ListComparison
        Int32List Int32ListComparison Int32x4 Int32x4List Int64List Int64ListComparison
        Int8List Int8ListComparison TypedData TypedDataList Uint16List Uint16ListComparison
        Uint32List Uint32ListComparison Uint64List Uint64ListComparison Uint8ClampedList
        Uint8ClampedListComparison Uint8List Uint8ListComparison
    """,
}
_NAMES = {library: frozenset(names.split()) for library, names in LIBRARIES.items()}


def provides(library: str, name: str) -> bool | None:
    """None if the names of the library are not known."""
    return name in _NAMES[library] if library in _NAMES else None
