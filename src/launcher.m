//
//  ClaudeCode.app launcher (iGhostVT)
//
//  Starts one fixed command, the package's own `claude` wrapper, in a new iGhostVT
//  session (`ighostvt-cli new -- zsh claude`) and opens that session through the
//  navigation-only link `ighostvt://session/<id>`. Nothing from outside the app
//  reaches the command line, so there is no URL that could make it run anything else.
//

#import <UIKit/UIKit.h>
#import <spawn.h>
#import <stdlib.h>
#import <sys/wait.h>
#import <unistd.h>

extern char **environ;

// The bootstrap root: whatever precedes /Applications/ClaudeCode.app (/var/jb on rootless).
static NSString *Prefix(void) {
    NSString *bundle = NSBundle.mainBundle.bundlePath;
    NSRange r = [bundle rangeOfString:@"/Applications/" options:NSBackwardsSearch];
    return r.location == NSNotFound ? @"/var/jb" : [bundle substringToIndex:r.location];
}

static BOOL Run(NSArray<NSString *> *args, NSString **output) {
    char *argv[16] = {0};
    for (NSUInteger i = 0; i < args.count && i < 15; i++) argv[i] = (char *)args[i].UTF8String;

    int fds[2];
    if (pipe(fds) != 0) return NO;
    posix_spawn_file_actions_t actions;
    posix_spawn_file_actions_init(&actions);
    posix_spawn_file_actions_adddup2(&actions, fds[1], STDOUT_FILENO);
    posix_spawn_file_actions_addclose(&actions, fds[0]);
    pid_t pid = 0;
    int rc = posix_spawn(&pid, argv[0], &actions, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&actions);
    close(fds[1]);

    NSMutableData *data = [NSMutableData data];
    if (rc == 0) {
        char buf[256];
        ssize_t n;
        while ((n = read(fds[0], buf, sizeof(buf))) > 0) [data appendBytes:buf length:n];
    }
    close(fds[0]);
    if (rc != 0) return NO;

    int status = 0;
    if (waitpid(pid, &status, 0) < 0) return NO;
    if (output) *output = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    return WIFEXITED(status) && WEXITSTATUS(status) == 0;
}

@interface AppDelegate : UIResponder <UIApplicationDelegate>
@property (strong, nonatomic) UIWindow *window;
@property (strong, nonatomic) UILabel *statusLabel;
@property (nonatomic) BOOL busy;
@end

@implementation AppDelegate

- (void)setStatus:(NSString *)text {
    dispatch_async(dispatch_get_main_queue(), ^{ self.statusLabel.text = text; });
}

- (void)openClaude {
    if (self.busy) return;
    self.busy = YES;
    [self setStatus:@"Starting Claude Code…"];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSString *root = Prefix();
        NSString *out = nil;
        BOOL made = Run(@[[root stringByAppendingString:@"/usr/bin/ighostvt-cli"], @"new", @"--",
                          [root stringByAppendingString:@"/usr/bin/zsh"],
                          [root stringByAppendingString:@"/usr/local/bin/claude"]], &out);
        long long session = made ? out.longLongValue : 0;
        BOOL opened = session > 0 &&
            Run(@[[root stringByAppendingString:@"/usr/bin/uiopen"], @"--url",
                  [NSString stringWithFormat:@"ighostvt://session/%lld", session]], NULL);
        // Exit at once: once iGhostVT is in front this app gets suspended, and a suspended
        // copy would swallow the next tap on the icon.
        if (opened) exit(0);
        [self setStatus:@"Could not open iGhostVT.\n\nInstall iGhostVT and icli,\nthen tap the icon again."];
        dispatch_async(dispatch_get_main_queue(), ^{ self.busy = NO; });
    });
}

- (BOOL)application:(UIApplication *)application
        didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    self.window = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
    UIViewController *vc = [[UIViewController alloc] init];
    vc.view.backgroundColor = [UIColor colorWithRed:0.95 green:0.56 blue:0.2 alpha:1.0];

    UILabel *label = [[UILabel alloc] init];
    label.textColor = UIColor.whiteColor;
    label.textAlignment = NSTextAlignmentCenter;
    label.numberOfLines = 0;
    label.font = [UIFont systemFontOfSize:17.0 weight:UIFontWeightMedium];
    label.translatesAutoresizingMaskIntoConstraints = NO;
    [vc.view addSubview:label];
    [label.centerXAnchor constraintEqualToAnchor:vc.view.centerXAnchor].active = YES;
    [label.centerYAnchor constraintEqualToAnchor:vc.view.centerYAnchor].active = YES;
    [label.widthAnchor constraintEqualToAnchor:vc.view.widthAnchor constant:-48.0].active = YES;
    self.statusLabel = label;

    self.window.rootViewController = vc;
    [self.window makeKeyAndVisible];
    return YES;
}

- (void)applicationDidBecomeActive:(UIApplication *)application {
    [self openClaude];
}

@end

int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, NSStringFromClass(AppDelegate.class));
    }
}
