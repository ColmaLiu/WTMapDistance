[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Source,
    [string]$Python = 'python',
    [string]$BuildRoot = (Join-Path $PSScriptRoot '..\build\opencv'),
    [string]$Destination = (Join-Path $PSScriptRoot '..\build\cv-runtime')
)
$ErrorActionPreference = 'Stop'
$sourcePath = (Resolve-Path -LiteralPath $Source).Path
$commit = git -C $sourcePath rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $commit -ne '0654a42e19215ef25b1d367d822f3c630447e7c7') {
    throw 'Use the OpenCV 4.14.0 source checkout at 0654a42e19215ef25b1d367d822f3c630447e7c7.'
}
$build = [IO.Path]::GetFullPath($BuildRoot)
$output = [IO.Path]::GetFullPath($Destination)
$config = & $Python -c "import json, sys, sysconfig, numpy; from pathlib import Path; paths = [sys.executable, sysconfig.get_path('include'), Path(sys.base_prefix) / 'libs' / ('python%d%d.lib' % sys.version_info[:2]), numpy.get_include()]; print(json.dumps([Path(p).as_posix() for p in paths]))" | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $config.Count -ne 4) { throw 'Python and NumPy development headers are required.' }
$options = @(
    '-DBUILD_LIST=calib3d,features2d,imgcodecs,imgproc,python3',
    '-DBUILD_SHARED_LIBS=OFF', '-DBUILD_WITH_STATIC_CRT=OFF',
    '-DBUILD_TESTS=OFF', '-DBUILD_PERF_TESTS=OFF', '-DBUILD_EXAMPLES=OFF',
    '-DBUILD_DOCS=OFF', '-DBUILD_opencv_apps=OFF', '-DBUILD_JAVA=OFF',
    '-DWITH_IPP=OFF', '-DWITH_ITT=OFF', '-DWITH_OPENCL=OFF',
    '-DWITH_ADE=OFF', '-DWITH_EIGEN=OFF', '-DWITH_LAPACK=OFF',
    '-DCPU_BASELINE=SSE3', '-DCPU_DISPATCH=AVX2',
    '-DWITH_JPEG=ON', '-DWITH_PNG=ON', '-DWITH_TIFF=OFF',
    '-DWITH_WEBP=OFF', '-DWITH_AVIF=OFF', '-DWITH_OPENJPEG=OFF',
    '-DWITH_JASPER=OFF', '-DWITH_OPENEXR=OFF', '-DWITH_GDAL=OFF',
    '-DWITH_FFMPEG=OFF', '-DWITH_MSMF=OFF',
    '-DOPENCV_SKIP_PYTHON_LOADER=ON', '-DOPENCV_PYTHON3_INSTALL_PATH=.',
    '-DOPENCV_LICENSES_INSTALL_PATH=licenses',
    '-DPYTHON3_LIMITED_API=OFF', "-DPYTHON3_EXECUTABLE=$($config[0])",
    "-DPYTHON3_INCLUDE_DIR=$($config[1])", "-DPYTHON3_LIBRARY=$($config[2])",
    "-DPYTHON3_NUMPY_INCLUDE_DIRS=$($config[3])"
)
& cmake -S $sourcePath -B $build -G 'Visual Studio 17 2022' -A x64 @options
if ($LASTEXITCODE -ne 0) { throw 'OpenCV configuration failed.' }
& cmake --build $build --config MinSizeRel --target opencv_python3 --parallel
if ($LASTEXITCODE -ne 0) { throw 'OpenCV compilation failed.' }
$modules = @(Get-ChildItem -LiteralPath $build -Recurse -Filter 'cv2*.pyd' -File)
if ($modules.Count -ne 1) { throw "Expected one cv2 extension in $build. Found $($modules.Count)." }
$null = New-Item -Path $output -ItemType Directory -Force
Copy-Item -LiteralPath $modules[0].FullName -Destination (Join-Path $output 'cv2.pyd') -Force
Copy-Item -LiteralPath (Join-Path $sourcePath 'LICENSE') -Destination (Join-Path $output 'OpenCV-LICENSE.txt') -Force
& cmake --install $build --config MinSizeRel --component licenses --prefix $output
if ($LASTEXITCODE -ne 0) { throw 'Installing the OpenCV dependency notices failed.' }
Push-Location -LiteralPath $output
try {
    & $Python -c "import cv2; from pathlib import Path; assert Path(cv2.__file__).resolve() == Path('cv2.pyd').resolve(); assert cv2.__version__ == '4.14.0'; assert cv2.SIFT_create() and cv2.BFMatcher(); print(cv2.__file__, Path(cv2.__file__).stat().st_size)"
    if ($LASTEXITCODE -ne 0) { throw 'The built module failed its import test.' }
} finally { Pop-Location }
