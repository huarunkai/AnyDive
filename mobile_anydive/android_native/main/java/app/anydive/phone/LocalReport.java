package app.anydive.phone;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

/** One local diagnostic. Never record messages, URLs, speech, user input or frames. */
final class LocalReport {
    static final String OVERLAY = "显示悬浮输入框";
    private static boolean installed;

    private static SharedPreferences state(Context c) {
        return c.getApplicationContext()
                .getSharedPreferences("sharing-health", Context.MODE_PRIVATE);
    }

    static void stage(Context context, String name) {
        SharedPreferences prefs = state(context);
        if (!installed) {
            Thread.UncaughtExceptionHandler prior = Thread.getDefaultUncaughtExceptionHandler();
            if (prior != null) {
                Thread.setDefaultUncaughtExceptionHandler(
                        (thread, error) -> {
                            try {
                                if (prefs.contains("stage")) {
                                    prefs.edit().putString("crash", summary(error)).commit();
                                }
                            } finally {
                                prior.uncaughtException(thread, error);
                            }
                        });
                installed = true;
            }
        }
        prefs.edit().putString("stage", name).remove("crash").apply();
    }

    static String summary(Throwable error) {
        String site = "";
        for (int depth = 0; depth < 6; depth++) {
            for (StackTraceElement frame : error.getStackTrace()) {
                if (frame.getClassName().startsWith("app.anydive.phone.")) {
                    site =
                            " · "
                                    + frame.getClassName()
                                            .substring(frame.getClassName().lastIndexOf('.') + 1)
                                    + "."
                                    + frame.getMethodName()
                                    + ":"
                                    + frame.getLineNumber();
                    break;
                }
            }
            if (error.getCause() == null || error == error.getCause()) break;
            error = error.getCause();
        }
        return error.getClass().getSimpleName() + site;
    }

    static String previous(MainActivity context) {
        SharedPreferences prefs = state(context);
        if (SessionService.running != null || !prefs.contains("stage")) return null;
        String stage = prefs.getString("stage", "");
        context.overlayFailed = OVERLAY.equals(stage);
        String crash = prefs.getString("crash", null);
        clear(context);
        return "上次在「"
                + stage
                + "」时"
                + (crash == null ? "进程中断" : "发生异常 · " + crash)
                + " · Android "
                + Build.VERSION.RELEASE
                + " (API "
                + Build.VERSION.SDK_INT
                + ")";
    }

    static void clear(Context context) {
        state(context).edit().clear().apply();
    }
}
