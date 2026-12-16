#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// Runs `block` and returns the `NSException` it raised, or nil when it
/// returned normally. AVAudioEngine raises Objective-C exceptions for a
/// device that is busy, half-connected or gone; Swift cannot catch those, so
/// the app would die. Callers turn the returned exception into a normal error.
NSException *_Nullable FreefallTryCatch(void (NS_NOESCAPE ^block)(void));

NS_ASSUME_NONNULL_END
