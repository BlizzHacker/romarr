#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// In-process CPython 3.13 bridge that starts the local ROMarr loopback server
/// on iOS, iPadOS, and macOS (100% standalone mode).
@interface ROMarrPythonBridge : NSObject

+ (nullable NSString *)startStandaloneWithDataDir:(NSString *)dataDir
                                       bundlePath:(NSString *)bundlePath
                                            error:(NSError * _Nullable * _Nullable)error;

@end

NS_ASSUME_NONNULL_END
