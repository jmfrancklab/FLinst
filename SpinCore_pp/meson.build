installed_config = configure_file(
  input: 'config_params.yaml',
  output: 'config_params.yaml',
  command: [py, files('build_config.py'), '@INPUT@', '@OUTPUT@',
            get_option('spincore_backend')],
  install: true,
  install_dir: py.get_install_dir(subdir: 'SpinCore_pp'),
)
installation = run_command(py, ['-c',
  'import sys,yaml; c=yaml.safe_load(open(sys.argv[1]))["_installation"]; print(c["backend"]); print(c["board_index"])',
  installed_config], check: true).stdout().strip().split('\n')
backend = installation[0]
configuration = configuration_data()
configuration.set('FLINST_BOARD_INDEX', installation[1].to_int())
configure_file(output: 'spincore_config.h', configuration: configuration)

numpy_inc = get_option('numpy')
if not fs.is_dir(numpy_inc)
  numpy_inc = run_command(py, ['-c',
    'import numpy; print(numpy.get_include())'], check: true).stdout().strip()
endif

swig_args = []
native_args = []
native_deps = []
native_sources = []
native_includes = [include_directories('.'), include_directories(numpy_inc)]
if backend == 'usb'
  swig_args += ['-DFLINST_USB']
  native_args += ['-DFLINST_USB_ONLY',
                  '-DVER_STRING_API="FLInst USB source build"']
  native_includes += [include_directories('../SpinAPI/src')]
  native_sources += files('SpinCore_pp_usb.c',
    '../SpinAPI/src/caps.c', '../SpinAPI/src/debug.c',
    '../SpinAPI/src/if.c', '../SpinAPI/src/spinapi.c',
    '../SpinAPI/src/usb.c', '../SpinAPI/src/util.c',
    '../SpinAPI/src/driver-stub.c')
  if host_machine.system() == 'darwin'
    native_sources += files('../SpinAPI/src/driver-usb-macos.c')
    native_deps += dependency('appleframeworks',
                              modules: ['IOKit', 'CoreFoundation'])
  else
    error('FLInst USB currently supports macOS only; Windows USB is deferred. Use -Dspincore_backend=pci for the existing Windows PCI backend.')
  endif
else
  if host_machine.system() != 'windows'
    error('The existing MRI SpinAPI PCI backend requires Windows')
  endif
  if installation[1].to_int() != 0
    error('The legacy PCI adapter supports only its default board index 0')
  endif
  native_sources += files('SpinCore_pp.c')
  if fs.is_dir(get_option('conda_headers'))
    native_includes += include_directories(get_option('conda_headers'))
  endif
  native_deps += declare_dependency(link_args: [
    '-L' + get_option('conda_libs'),
    '-L' + meson.current_source_dir(), '-lmrispinapi64'])
endif

spincore_swig = custom_target(
  'SpinCore_pp_wrap',
  output: ['SpinCore_pp_wrap.c', 'SpinCore_pp.py'],
  input: 'SpinCore_pp.i',
  command: [find_program('swig'), '-python'] + swig_args +
    ['-o', '@OUTPUT0@', '-outdir', '@OUTDIR@', '@INPUT@'],
  build_by_default: true,
  install: true,
  install_dir: py.get_install_dir(subdir: 'SpinCore_pp'),
)
py.extension_module('_SpinCore_pp',
  sources: [spincore_swig[0]] + native_sources,
  include_directories: native_includes,
  dependencies: native_deps,
  c_args: native_args,
  install: true,
  install_dir: py.get_install_dir(subdir: 'SpinCore_pp'),
)

install_data('../SpinAPI/src/License.txt',
  install_dir: py.get_install_dir(subdir: 'SpinCore_pp'),
  rename: 'SpinAPI-LICENSE.txt')
