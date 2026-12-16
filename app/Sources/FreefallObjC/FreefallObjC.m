#import "FreefallObjC.h"

NSException *_Nullable FreefallTryCatch(void (NS_NOESCAPE ^block)(void)) {
    @try {
        block();
    } @catch (NSException *exception) {
        return exception;
    }
    return nil;
}
