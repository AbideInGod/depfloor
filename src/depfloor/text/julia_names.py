"""What Julia itself and its standard library export, in any version since 1.6."""

NAMES = frozenset(
    """
    @Kwargs @MIME_str @NamedTuple @__DIR__ @__FILE__ @__FUNCTION__ @__LINE__ @__MODULE__
    @__doc__ @__dot__ @acquire @activate @allocated @allocations @artifact_str @assert
    @assume_effects @async @atomic @atomiconce @atomicreplace @atomicswap @b_str @big_str
    @boundscheck @ccall @cfunction @cmd @coalesce @code_llvm @code_lowered @code_native
    @code_typed @code_warntype @constprop @cpu_supports @dateformat_str @debug @deprecate
    @deprecate_binding @distributed @doc @doc_str @edit @elapsed @enum @error @eval @evalpoly
    @everywhere @fastmath @fetch @fetchfrom @functionloc @generated @gensym @goto @html_str
    @inbounds @inferred @info @inline @int128_str @invoke @invokelatest @ip_str @isdefined
    @kwdef @label @lazy_str @less @locals @lock @lock_conflicts @logmsg @macroexpand
    @macroexpand1 @main @md_str @methods @noinline @nospecialize @nospecializeinfer @pkg_str
    @polly @printf @profile @profile_walltime @propagate_inbounds @r_str @raw_str @s_str @show
    @showtime @simd @something @spawn @spawnat @specialize @sprintf @static @sync @task @test
    @test_broken @test_deprecated @test_logs @test_nowarn @test_skip @test_throws @test_warn
    @testset @text_str @threadcall @time @time_imports @timed @timev @trace_compile
    @trace_dispatch @uint128_str @v_str @view @views @warn @which @world ARGS AboveMaxLevel
    AbstractArray AbstractChannel AbstractChar AbstractDict AbstractDisplay AbstractFloat
    AbstractIrrational AbstractLock AbstractLogger AbstractMatch AbstractMatrix AbstractOneTo
    AbstractPattern AbstractPipe AbstractREPL AbstractRNG AbstractRange AbstractSerializer
    AbstractSet AbstractSlices AbstractSparseArray AbstractSparseMatrix
    AbstractSparseMatrixCSC AbstractSparseVector AbstractString AbstractTriangular
    AbstractUnitRange AbstractVecOrMat AbstractVector AbstractWorkerPool Adjoint Allocs Any
    Apps Apr April ArgumentError Array AssertionError AsyncCondition AtomicMemory
    AtomicMemoryRef Aug August BLAS BTFPermutation Base64DecodePipe Base64EncodePipe BasicREPL
    BelowMinLevel Bidiagonal BigFloat BigInt BitArray BitMatrix BitSet BitVector Bool
    BoundsError Broadcast BufferStream BunchKaufman BunchPivot BundledLazyLibraryPath C_NULL
    CachingPool CanonicalIndexError CapturedException CartesianIndex CartesianIndices Cchar
    Cdouble Cfloat Channel Char Checked Cholesky CholeskyPivoted Cint Cintmax_t Clong
    Clonglong ClusterManager Cmd CodeUnits Colon ColumnNorm ColumnOrdering ColumnSlices
    Comments Complex ComplexF16 ComplexF32 ComplexF64 ComposedFunction CompositeException
    ConcurrencyViolationError Condition ConsoleLogger Core Cptrdiff_t Cshort Csize_t Cssize_t
    Cstring Cuchar Cuint Cuintmax_t Culong Culonglong Cushort Cvoid Cwchar_t Cwstring
    DEPOT_PATH DL_LOAD_PATH DataType Date DateFormat DatePeriod DateTime Day Debug Dec
    December DenseArray DenseMatrix DenseSolver DenseVecOrMat DenseVector Diagonal Dict
    DimensionMismatch Dims DirEntry DivideError Docs DomainError Downloader ENDIAN_BOM ENV
    EOFError Eigen Enum Error ErrorException Event Exception ExponentialBackOff Expr FDWatcher
    Factorization Feb February FieldError FileMonitor Filesystem Fix Fix1 Fix2 Float16 Float32
    Float64 FolderMonitor Format Fri Friday Function Future GC GeneralizedEigen GeneralizedSVD
    GeneralizedSchur Generator GenericArray GenericDict GenericMemory GenericMemoryRef
    GenericOrder GenericSet GenericSparseLU GenericString GitConfig GitRepo Givens GlobalRef
    HMAC_CTX HTML Hermitian Hessenberg Hour I IO IOBuffer IOContext IOServer IOStream IPAddr
    IPv4 IPv6 IR ISODateFormat ISODateTimeFormat ISOTimeFormat ISOTimestampFormat IdDict IdSet
    ImmutableDict IndexCartesian IndexLinear IndexStyle InexactError Inf Inf16 Inf32 Inf64
    Info InitError InsertionSort Int Int128 Int16 Int32 Int64 Int8 Integer InterruptException
    InvalidStateException Irrational IteratorEltype IteratorSize Iterators Jan January Jul
    July Jun June KeyError LAPACK LDLt LDLtPivoted LOAD_PATH LQ LU LazyLibrary
    LazyLibraryCallback LazyLibraryPath LazyString Libc LinRange LineEditREPL LineNumberNode
    LinearIndices LoadError Lockable LogLevel LogRange LogRecord LowerTriangular MD MIME Main
    Mar March MathConstants Matrix May Memory MemoryRef MergeSort MersenneTwister Meta Method
    MethodError Microsecond Millisecond Minute Missing MissingException Module Mon Monday
    Month NTuple NaN NaN16 NaN32 NaN64 NamedTuple Nanosecond NoPivot Nothing Nov November
    NullLogger Number OS_HANDLE Oct October OncePerProcess OncePerTask OncePerThread OneTo
    Order OrdinalRange Out OutOfMemoryError OverflowError PKGMODE_MANIFEST PKGMODE_PROJECT
    PRESERVE_ALL PRESERVE_ALL_INSTALLED PRESERVE_DIRECT PRESERVE_NONE PRESERVE_SEMVER
    PRESERVE_TIERED PRESERVE_TIERED_INSTALLED PROGRAM_FILE PackageMode PackageSpec Pair Pairs
    Parser ParserError PartialQuickSort Period PermutedDimsArray Pipe PipeBuffer PipeEndpoint
    PollingFileWatcher PreserveLevel ProcessExitedException ProcessFailedException Ptr QR
    QRPivoted Quarter QuickSort QuoteNode RFC1123Format RTLD_DEEPBIND RTLD_FIRST RTLD_GLOBAL
    RTLD_LAZY RTLD_LOCAL RTLD_NODELETE RTLD_NOLOAD RTLD_NOW RandomDevice Rational RawFD
    ReadOnlyMemoryError Real ReentrantLock Ref Regex RegexMatch Registry RegistrySpec
    RemoteChannel RemoteException RequestError Response Returns RoundDown RoundFromZero
    RoundNearest RoundNearestTiesAway RoundNearestTiesUp RoundToZero RoundUp RoundingMode
    RowMaximum RowNonZero RowSlices SHA1_CTX SHA224_CTX SHA256_CTX SHA2_224_CTX SHA2_256_CTX
    SHA2_384_CTX SHA2_512_224_CTX SHA2_512_256_CTX SHA2_512_CTX SHA384_CTX SHA3_224_CTX
    SHA3_256_CTX SHA3_384_CTX SHA3_512_CTX SHA512_CTX SHAKE_128_CTX SHAKE_256_CTX SIGALRM
    SIGCHLD SIGCONT SIGHUP SIGINFO SIGINT SIGKILL SIGPIPE SIGQUIT SIGTERM SIGUSR1 SIGUSR2
    SIGWINCH SVD Sampler SamplerSimple SamplerTrivial SamplerType Sat Saturday Schur
    ScopedValues Second SegmentationFault Semaphore Sep September Serializer Set SharedArray
    SharedMatrix SharedVector SignalCondition Signed SimpleLogger Slices Some Sort
    SparseFactorization SparseLU SparseMatrixCSC SparseOrdering SparseQ SparseSolver
    SparseVector StackOverflowError StackTraces StepRange StepRangeLen StreamREPL StridedArray
    StridedMatrix StridedVecOrMat StridedVector String StringIndexError StringView SubArray
    SubString SubstitutionString Sun Sunday SymTridiagonal Symbol Symmetric SymmetricOrdering
    Sys SystemError TCPSocket TTY Task TaskFailedException TaskLocalRNG TerminalMenus
    TestLogger TestSetException Text TextDisplay Threads Thu Thursday Time TimePeriod TimeType
    TimeZone Timer Timestamp Transpose Tridiagonal Tue Tuesday Tuple Type TypeEq TypeError
    TypeVar UDPSocket UInt UInt128 UInt16 UInt32 UInt64 UInt8 UPLEVEL_MAJOR UPLEVEL_MINOR
    UPLEVEL_PATCH UTC UUID UndefInitializer UndefKeywordError UndefRefError UndefVarError
    UniformScaling Union UnionAll UnitLowerTriangular UnitRange UnitUpperTriangular Unsigned
    UpgradeLevel UpperHessenberg UpperTriangular VERSION Val Vararg VecElement VecOrMat Vector
    VersionNumber Warn WeakKeyDict WeakRef Wed Wednesday Week WorkerConfig WorkerPool Xoshiro
    Year __precompile__ abs abs2 abspath accept accumulate accumulate! acos acosd acosh acot
    acotd acoth acquire acsc acscd acsch activate active_manifest active_project add
    add_dependency! add_fake_meta addenv addprocs adjoint adjoint! aliasparts all all!
    allequal allunique angle any any! append! applicable apropos argmax argmin arrayref
    arrayset arraysize artifact_exists artifact_hash artifact_meta artifact_path ascii asec
    asecd asech asin asind asinh asyncmap asyncmap! atan atand atanh atexit atreplinit axes
    axpby! axpy! backtrace base64decode base64encode basename big bind binomial bitrand
    bitreverse bitrotate bitsizeof bitstring blackbox blockdiag broadcast broadcast! bswap
    btfperm build bunchkaufman bunchkaufman! bytes2hex bytesavailable callers canonicalize cat
    catch_backtrace catch_exceptions cbrt cconvert cd ceil cglobal channel_from_id
    check_same_host checkaliasing checkbounds checked_length checkindex checkoverlap
    checksquare chmod cholesky cholesky! chomp chop chopprefix chopsuffix chown circcopy!
    circshift circshift! cis cispi clamp clamp! cld cldmod1 clear clear! clear_malloc_data
    clipboard close closewrite cluster_cookie cmp coalesce code_llvm code_lowered code_native
    code_typed code_warntype codepoint codeunit codeunits collect compat complex cond
    condskeel conj conj! connect const_arrayref contains contractuser convert copy copy!
    copy_adjoint! copy_transpose! copyline copysign copyto! copytrito! copyuntil cor cos cosc
    cosd cosh cospi cot cotd coth count count! count_ones count_zeros countlines cov cp cross
    csc cscd csch ctime ctruncate cumprod cumprod! cumsum cumsum! current_exceptions
    current_logger current_task datetime2julian datetime2rata datetime2unix day dayabbr
    dayname dayofmonth dayofquarter dayofweek dayofweekofmonth dayofyear daysinmonth
    daysinyear daysofweekinmonth decompose deepcopy deepmightalias default_downloader!
    default_ordering default_rng default_worker_pool deg2rad delete! deleteat! denominator
    depwarn deserialize det detach detect_ambiguities detect_closure_boxes
    detect_closure_boxes_all_modules detect_unbound_args develop devnull diag diagind diagm
    diagview diff digest! digits digits! dirname disable_logging disable_sigint diskstat
    display displayable displaysize div divrem dlclose dlext dllist dlopen dlopen_e dlpath
    dlsym dlsym_e donotdelete dot download dropdims droptol! dropzeros dropzeros! dump dup
    eachcol eachentry eachindex eachline eachmatch eachrow eachrsplit eachslice eachsplit edit
    eigen eigen! eigmax eigmin eigvals eigvals! eigvecs elsize eltype empty empty! endswith
    enumerate eof eps error errormonitor esc escape_microsoft_c_args escape_raw_string
    escape_string evalfile evalpoly exit exit_on_sigint exp exp10 exp2 expanduser expm1
    exponent extrema extrema! factorial factorize falses fd fdio fetch fieldcount fieldindex
    fieldname fieldnames fieldoffset fieldtype fieldtypes filemode filesize fill fill!
    fillband! fillstored! filter filter! filterfirst finalize finalizer find_artifacts_toml
    find_library findall findfirst findlast findmax findmax! findmin findmin! findnext findnz
    findprev first firstdayofmonth firstdayofquarter firstdayofweek firstdayofyear firstindex
    fkeep! flatten fld fld1 fldmod fldmod1 flipsign float floatmax floatmin floor flush fma
    foldl foldr foreach format fourthroot free frexp front ftranspose! fullname functionloc gc
    gcd gcdx generate generating_output gensym get get! get_extension get_zero_subnormals
    getaddrinfo getalladdrinfo getcolptr getfield getglobal gethostname getindex getipaddr
    getipaddrs getkey getnameinfo getnzval getpeername getpid getproperty getrowval
    getsockname givens global global_logger gperm graphemes growat! handle_message hardlink
    has_offset_axes has_system_clipboard hasfield hash haskey hasmethod hasproperty haszero
    hcat hermitian hermitian_type hermitianpart hermitianpart! hessenberg hessenberg!
    hex2bytes hex2bytes! hmac_sha1 hmac_sha224 hmac_sha256 hmac_sha2_224 hmac_sha2_256
    hmac_sha2_384 hmac_sha2_512 hmac_sha384 hmac_sha3_224 hmac_sha3_256 hmac_sha3_384
    hmac_sha3_512 hmac_sha512 homedir hour htol hton hvcat hvncat hypot identify_package
    identity ifelse ignorestatus im imag in in! include_dependency include_string indexin
    indexpids indtype init init_worker insert! insertdims insorted instances instantiate
    interrupt intersect intersect! inv invmod invoke invokelatest invperm invpermute! isa
    isa_ast_node isabspath isabstracttype isambiguous isapprox isascii isassigned isbanded
    isbinaryoperator isbits isbitstype isblockdev ischardev iscntrl isconcretetype isconst
    isdefined isdefinedglobal isdiag isdigit isdir isdirpath isdisjoint isdispatchtuple isdone
    isempty isequal isequal_normalized iseven isexecutable isexported isexpr isfieldatomic
    isfifo isfile isfinite isfull ishermitian isidentifier isinf isinteger isinteractive
    isleapyear isless isletter islink islinklocaladdr islocked islowercase ismalformed
    ismarked ismissing ismount ismutable ismutabletype isnan isnegative isnothing isnumeric
    isodd isone isopen isoperator isoverlong isoweekdate isoyear ispath isperm isposdef
    isposdef! ispositive ispow2 isprimitivetype isprint ispublic ispunct isqrt isreadable
    isreadonly isready isreal issetequal issetgid issetuid issingletontype issocket issorted
    isspace issparse issticky isstructtype issubnormal issubset issuccess issymmetric
    istaskdone istaskfailed istaskstarted istextmime istril istriu isunaryoperator isunordered
    isuppercase isvalid iswritable isxdigit iszero iterate jit_total_bytes join
    join_multicast_group joinpath julian2datetime keepat! keys keytype kill kron kron! last
    lastdayofmonth lastdayofquarter lastdayofweek lastdayofyear lastindex launch lcm ldexp
    ldiv! ldlt ldlt! leading_ones leading_zeros leave_multicast_group length less link_pipe!
    listen listenany lmul! lmulinplace load_path localindices locate_package lock log log10
    log1p log2 logabsdet logdet logrange lowercase lowercasefirst lowrankdowndate
    lowrankdowndate! lowrankupdate lowrankupdate! lpad lq lq! lstat lstrip ltoh ltruncate lu
    lu! lyap macroexpand macroexpand! manage map map! mapfoldl mapfoldr mapreduce mapslices
    mark match max maximum maximum! maxintfloat mean mean! median median! memoryindex
    memoryref merge merge! mergewith mergewith! methods methodswith microsecond middle
    millisecond min min_enabled_level minimum minimum! minmax minute missing mkdir mkpath
    mkpidlock mktemp mktempdir mmap mod mod1 mod2pi modf modifyfield! modifyglobal!
    modifyproperty! moduleroot month monthabbr monthday monthname mtime mul! mul_hi muladd mv
    myid nameof names nand nanosecond ncodeunits ndigits ndims nextfloat nextind nextpow
    nextprod nfields nnz nonmissingtype nonzeroinds nonzeros nor norm normalize normalize!
    normpath nothing notify notnothing now nprocs ntoh ntuple nullspace numerator nworkers
    nzcols nzrange nzrows objectid objects occursin oftype one ones oneunit only open
    operator_associativity operator_precedence operm opnorm ordering_permute! ordschur
    ordschur! pairs parent parentindices parentmodule parse parsefile partialsort partialsort!
    partialsortperm partialsortperm! pathof peakflops peek permute permute! permutedims
    permutedims! pi pin pinv pipeline pkgdir pkgrevision pkgversion pmap pointer
    pointer_from_objref poll_fd poll_file pop! popat! popdisplay popfirst! position powermod
    precision precompile prepend! prevfloat prevind prevpow print println printstyled
    process_exited process_messages process_running procs prod prod! promote promote_rule
    promote_shape promote_type promote_typejoin propertynames push! pushdisplay pushfirst!
    put! pwd qr qr! quantile quantile! quarterofyear quoted rad2deg rand rand! randcycle
    randcycle! randexp randexp! randn randn! randperm randperm! randstring randsubseq
    randsubseq! range rank rata2datetime rationalize raw_substring rcond rdiv! read read!
    readavailable readbytes! readchomp readdir readdlm readeach readline readlines readlink
    readonly readuntil real realpath recv recvfrom redirect_stderr redirect_stdin
    redirect_stdio redirect_stdout redisplay redo reduce reenable_sigint reflect! reim
    reinterpret release relpath rem rem2pi remote remote_do remotecall remotecall_eval
    remotecall_fetch remotecall_wait remoteref_id remove_linenums! rename repeat replace
    replace! replacefield! replaceglobal! replaceproperty! repr request
    require_one_based_indexing reset reseteof reshape resize! resolve rest rethrow retrieve
    retry reverse reverse! reverseind rm rmprocs rmul! rmulinplace rot180 rotate! rotl90
    rotr90 round rounding rowvals rpad rsplit rstrip rtruncate run runtests samefile schedule
    schur schur! sdata searchsorted searchsortedfirst searchsortedlast sec secd sech second
    seed! seek seekend seekstart select_downloadable_artifacts selectdim send serialize
    set_zero_subnormals setcpuaffinity setdiff setdiff! setenv setfield! setfieldonce! setgid
    setglobal! setglobalonce! setindex! setprecision setproperty! setpropertyonce! setrounding
    setuid sha1 sha224 sha256 sha2_224 sha2_256 sha2_384 sha2_512 sha2_512_224 sha2_512_256
    sha384 sha3_224 sha3_256 sha3_384 sha3_512 sha512 shake128 shake256 shell_escape
    shell_escape_csh shell_escape_posixly shell_escape_wincmd shell_split shouldlog show
    show_invalid showable showarg showerror shuffle shuffle! sign signal_name signbit signed
    significand sigrtmax sigrtmin similar sin sinc sincos sincosd sincospi sind sinh sinpi
    size sizehint! sizeof skip skipchars skipmissing sleep something sort sort! sortperm
    sortperm! sortslices sparse sparse! sparse_det sparse_factorize sparse_hcat sparse_hvcat
    sparse_ldiv sparse_ldiv! sparse_ldiv_widens sparse_logabsdet sparse_lowrankdowndate!
    sparse_lowrankupdate! sparse_matrixtype sparse_qdet sparse_qmul! sparse_rank sparse_rcond
    sparse_refactorize! sparse_rmulq! sparse_solver_default sparse_vcat sparse_workspace
    sparselu sparsevec spdiagm splat splice! split split_rest splitdir splitdrive splitext
    splitpath sprand sprandn sprank sprint spzeros spzeros! sqrt stack stacktrace start_worker
    startswith stat status std stderr stdin stdm stdout step stride strides string stringmime
    strip subtypes success sum sum! summary summarysize supertype supertypes svd svd! svdvals
    svdvals! swapfield! swapglobal! swapproperty! sylvester symdiff symdiff! symlink symmetric
    symmetric_type systemerror tail take! take_heap_snapshot take_page_profile takestring! tan
    tand tanh tanpi tap task_local_storage tempdir tempname test text_colors textwidth thisind
    throw throw_solver_keywords time time_ns timedwait timestamp2unix titlecase to_index
    to_indices today tofirst tolast tonext toprev touch tr trailing_ones trailing_zeros
    transcode transpose transpose! tril tril! triu triu! trues trunc truncate trylock
    trymkpidlock tryparse tryparsefile tuple typeassert typeintersect typejoin typemax typemin
    typeof uabs unannotate undef undo unescape_string union union! unique unique!
    unix2datetime unix2timestamp unlock unmark unsafe_convert unsafe_copyto! unsafe_load
    unsafe_modify! unsafe_pointer_to_objref unsafe_read unsafe_replace! unsafe_store!
    unsafe_string unsafe_swap! unsafe_trunc unsafe_wrap unsafe_write unsetindex!
    unsetindex_atomic! unshare! unsigned unsplat unwatch_folder update update! uperm uplo
    uppercase uppercasefirst uuid1 uuid4 uuid5 uuid7 uuid_version valtype values var varinfo
    varm vcat vec vect versioninfo view wait waitall waitany walkdir watch_file watch_folder
    week weeksinyear which why widemul widen windowserror with with_logger withenv
    worker_id_from_socket workers write writedlm writepartial xor year yearmonth yearmonthday
    yield yieldto zero zeros zeroslike zip π ℯ
    """.split()
)
MODULES = frozenset(
    """
    ArgTools Artifacts Base Base64 CRC32c Core Dates DelimitedFiles Distributed Downloads
    FileWatching Future InteractiveUtils LazyArtifacts LibCURL LibGit2 Libdl LinearAlgebra Logging
    Main Markdown Mmap NetworkOptions Pkg Printf Profile REPL Random SHA Serialization
    SharedArrays Sockets SparseArrays Statistics StyledStrings SuiteSparse TOML Tar Test UUIDs
    Unicode
    """.split()
)
