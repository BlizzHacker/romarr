#import "PythonBridge.h"
#import <Python/Python.h>

static NSString * _Nullable sRunningURL = nil;
static PyThreadState * _Nullable sSavedThreadState = NULL;

@implementation ROMarrPythonBridge

+ (nullable NSString *)startStandaloneWithDataDir:(NSString *)dataDir
                                       bundlePath:(NSString *)bundlePath
                                            error:(NSError * _Nullable * _Nullable)error {
    @synchronized (self) {
        if (sRunningURL != nil) {
            return sRunningURL;
        }

        NSString *pythonApp = [bundlePath stringByAppendingPathComponent:@"python-app"];
        NSString *sitePackages = [pythonApp stringByAppendingPathComponent:@"site-packages"];

        // Locate Python.framework stdlib inside the app bundle (Frameworks/Python.framework).
        NSBundle *mainBundle = [NSBundle mainBundle];
        NSString *frameworksDir = mainBundle.privateFrameworksPath ?: [bundlePath stringByAppendingPathComponent:@"Frameworks"];
        NSString *pythonFramework = [frameworksDir stringByAppendingPathComponent:@"Python.framework"];

        // iOS uses Python.framework/lib/python3.13; macOS uses Python.framework/Resources/lib/python3.13 or Versions/Current/lib/python3.13.
        NSFileManager *fm = [NSFileManager defaultManager];
        NSArray<NSString *> *homeCandidates = @[
            pythonFramework,
            [pythonFramework stringByAppendingPathComponent:@"Resources"],
            [pythonFramework stringByAppendingPathComponent:@"Versions/Current"],
            [pythonFramework stringByAppendingPathComponent:@"Versions/3.13"],
        ];
        NSString *pythonHome = pythonFramework;
        for (NSString *cand in homeCandidates) {
            NSString *lib = [cand stringByAppendingPathComponent:@"lib/python3.13"];
            if ([fm fileExistsAtPath:lib]) {
                pythonHome = cand;
                break;
            }
        }

        NSString *stdlibDir = [pythonHome stringByAppendingPathComponent:@"lib/python3.13"];
        NSString *libDynload = [stdlibDir stringByAppendingPathComponent:@"lib-dynload"];

        PyStatus status;
        PyConfig config;
        PyConfig_InitPythonConfig(&config);
        config.isolated = 1;
        config.use_environment = 0;
        config.write_bytecode = 0;
        config.install_signal_handlers = 0;
        config.module_search_paths_set = 1;

        status = PyConfig_SetBytesString(&config, &config.home, pythonHome.fileSystemRepresentation);
        if (PyStatus_Exception(status)) {
            PyConfig_Clear(&config);
            if (error) {
                *error = [NSError errorWithDomain:@"org.romarr.python"
                                             code:1
                                         userInfo:@{NSLocalizedDescriptionKey: @"Failed to configure Python home."}];
            }
            return nil;
        }

        NSArray<NSString *> *searchPaths = @[stdlibDir, libDynload, pythonApp, sitePackages];
        for (NSString *path in searchPaths) {
            wchar_t *wpath = Py_DecodeLocale(path.fileSystemRepresentation, NULL);
            if (wpath != NULL) {
                PyWideStringList_Append(&config.module_search_paths, wpath);
                PyMem_RawFree(wpath);
            }
        }

        status = Py_InitializeFromConfig(&config);
        PyConfig_Clear(&config);
        if (PyStatus_Exception(status)) {
            if (error) {
                NSString *msg = status.err_msg
                    ? [NSString stringWithUTF8String:status.err_msg]
                    : @"Embedded Python failed to initialize.";
                *error = [NSError errorWithDomain:@"org.romarr.python"
                                             code:2
                                         userInfo:@{NSLocalizedDescriptionKey: msg}];
            }
            return nil;
        }

        PyObject *module = PyImport_ImportModule("apple_backend");
        if (module == NULL) {
            NSString *msg = [self fetchPythonError] ?: @"Could not import apple_backend.";
            if (error) {
                *error = [NSError errorWithDomain:@"org.romarr.python"
                                             code:3
                                         userInfo:@{NSLocalizedDescriptionKey: msg}];
            }
            return nil;
        }

        PyObject *result = PyObject_CallMethod(module, "start", "s", dataDir.fileSystemRepresentation);
        Py_DECREF(module);
        if (result == NULL || !PyUnicode_Check(result)) {
            NSString *msg = [self fetchPythonError] ?: @"apple_backend.start() failed.";
            Py_XDECREF(result);
            if (error) {
                *error = [NSError errorWithDomain:@"org.romarr.python"
                                             code:4
                                         userInfo:@{NSLocalizedDescriptionKey: msg}];
            }
            return nil;
        }

        const char *utf8 = PyUnicode_AsUTF8(result);
        NSString *urlString = utf8 ? [NSString stringWithUTF8String:utf8] : nil;
        Py_DECREF(result);

        if (urlString.length == 0) {
            if (error) {
                *error = [NSError errorWithDomain:@"org.romarr.python"
                                             code:5
                                         userInfo:@{NSLocalizedDescriptionKey: @"Standalone server returned an empty URL."}];
            }
            return nil;
        }

        // Release the GIL so the Python HTTPServer daemon thread runs freely.
        sSavedThreadState = PyEval_SaveThread();
        sRunningURL = urlString;
        return sRunningURL;
    }
}

+ (nullable NSString *)fetchPythonError {
    if (!PyErr_Occurred()) {
        return nil;
    }
    PyObject *ptype = NULL, *pvalue = NULL, *ptrace = NULL;
    PyErr_Fetch(&ptype, &pvalue, &ptrace);
    PyErr_NormalizeException(&ptype, &pvalue, &ptrace);
    NSString *desc = nil;
    if (pvalue != NULL) {
        PyObject *strObj = PyObject_Str(pvalue);
        if (strObj != NULL) {
            const char *cstr = PyUnicode_AsUTF8(strObj);
            if (cstr != NULL) {
                desc = [NSString stringWithUTF8String:cstr];
            }
            Py_DECREF(strObj);
        }
    }
    Py_XDECREF(ptype);
    Py_XDECREF(pvalue);
    Py_XDECREF(ptrace);
    return desc;
}

@end
