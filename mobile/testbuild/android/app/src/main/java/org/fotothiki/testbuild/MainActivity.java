package org.fotothiki.testbuild;

import android.app.Activity;
import android.graphics.Bitmap;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.Log;
import android.widget.Button;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.TextView;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Fotothiki's Android test build (issue #12). A plain Android screen; all image work is the desktop app's own
 * Python code (fotothiki.core) through Chaquopy.
 *
 * Inputs are pushed by mobile/testbuild/run_on_device.sh into this app's external files folder:
 * sony_a7m3.ARW, sony_a7m3.jpg, preview.npy (+ .npz), and optionally sftp_test.json. Results go to out/.
 * Start with the extra "autorun" (am start ... --ez autorun true) to run the tests without a tap.
 */
public class MainActivity extends Activity {
    private static final String TAG = "FotothikiTest";
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final AtomicBoolean rendering = new AtomicBoolean(false);
    private TextView log;
    private ImageView image;
    private SeekBar exposure;
    private SeekBar shadows;
    private PyObject bench;
    private boolean sliderReady = false;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(24, 48, 24, 24);
        Button run = new Button(this);
        run.setText("Run the tests");
        image = new ImageView(this);
        image.setAdjustViewBounds(true);
        exposure = slider(root, "Exposure", 100, 70);   // -2.0 .. +2.0 EV in 0.04 steps, starts at +0.8
        shadows = slider(root, "Shadows", 200, 140);    // -100 .. +100, starts at +40
        log = new TextView(this);
        log.setTextIsSelectable(true);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(log);
        root.addView(run, 0);
        root.addView(image, 1, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 720));
        root.addView(scroll, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        setContentView(root);

        run.setOnClickListener(v -> worker.execute(this::runTests));
        worker.execute(this::startPython);
        if (getIntent().getBooleanExtra("autorun", false)) worker.execute(this::runTests);
    }

    private SeekBar slider(LinearLayout root, String label, int max, int start) {
        TextView name = new TextView(this);
        name.setText(label);
        SeekBar bar = new SeekBar(this);
        bar.setMax(max);
        bar.setProgress(start);
        bar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar s, int p, boolean user) { if (user) requestRender(); }
            @Override public void onStartTrackingTouch(SeekBar s) { }
            @Override public void onStopTrackingTouch(SeekBar s) { requestRender(); }
        });
        root.addView(name);
        root.addView(bar);
        return bar;
    }

    private void say(String line) {
        Log.i(TAG, line);
        runOnUiThread(() -> log.append(line + "\n"));
    }

    private void startPython() {
        long t0 = SystemClock.elapsedRealtime();
        if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
        long t1 = SystemClock.elapsedRealtime();
        bench = Python.getInstance().getModule("fotobench");
        long t2 = SystemClock.elapsedRealtime();
        say("Python started in " + (t1 - t0) + " ms; fotothiki.core, NumPy, Pillow and rawpy imported in " + (t2 - t1) + " ms");
        say(Python.getInstance().getModule("json").callAttr("dumps", bench.callAttr("versions")).toString());
    }

    private void runTests() {
        File files = getExternalFilesDir(null);
        File out = new File(files, "out");
        out.mkdirs();
        new File(out, "DONE").delete();
        String raw = new File(files, "sony_a7m3.ARW").getPath();
        String jpeg = new File(files, "sony_a7m3.jpg").getPath();
        String preview = new File(files, "preview.npy").getPath();
        PyObject json = Python.getInstance().getModule("json");
        try {
            say("Image test running (RAW full and half size, JPEG, preview)...");
            PyObject res = bench.callAttr("run", raw, jpeg, preview, out.getPath(), true);
            say("Image test: " + json.callAttr("dumps", res.callAttr("get", "times_ms")).toString());
            say("Device checks running (HTTPS, SFTP, hashing, Keystore)...");
            PyObject dev = Python.getInstance().getModule("devicechecks").callAttr("run", files.getPath(), raw);
            String devJson = json.callAttr("dumps", dev).toString();
            say("Device checks: " + devJson);
            // the timings of the slider path as the screen uses it, Python to Bitmap included
            openSlider(preview);
            long total = 0;
            int n = 10;
            for (int i = 0; i < n; i++) {
                exposure.setProgress(50 + 2 * i);
                total += renderNow();
            }
            String line = "{\"screen_slider_update_ms_mean\": " + (total / n) + "}";
            say("Screen slider update (render + Bitmap), mean of " + n + ": " + (total / n) + " ms");
            write(new File(out, "screen_results.json"), line);
            write(new File(out, "DONE"), "ok");
        } catch (Throwable e) {
            say("FAILED: " + Log.getStackTraceString(e));
            write(new File(out, "DONE"), "failed: " + e);
        }
    }

    private void openSlider(String preview) {
        int w = Math.max(image.getWidth(), 1080);
        double ms = bench.callAttr("open_for_slider", preview, w, 720).toDouble();
        say(String.format("Preview opened for the slider in %.0f ms", ms));
        sliderReady = true;
    }

    private void requestRender() {
        if (!sliderReady || !rendering.compareAndSet(false, true)) return;  // drop moves while one renders
        worker.execute(() -> { try { renderNow(); } finally { rendering.set(false); } });
    }

    /** One slider update: Python renders, Java turns the bytes into a Bitmap. Returns the milliseconds. */
    private long renderNow() {
        long t0 = SystemClock.elapsedRealtime();
        double ev = (exposure.getProgress() - 50) * 0.04;
        int sh = shadows.getProgress() - 100;
        byte[] rgba = bench.callAttr("render_rgba", ev, sh).toJava(byte[].class);
        int[] size = bench.callAttr("view_size").toJava(int[].class);
        Bitmap bmp = Bitmap.createBitmap(size[0], size[1], Bitmap.Config.ARGB_8888);
        bmp.copyPixelsFromBuffer(ByteBuffer.wrap(rgba));
        long ms = SystemClock.elapsedRealtime() - t0;
        runOnUiThread(() -> image.setImageBitmap(bmp));
        Log.i(TAG, "slider update " + ms + " ms");
        return ms;
    }

    private void write(File f, String text) {
        try (FileOutputStream o = new FileOutputStream(f)) {
            o.write(text.getBytes(StandardCharsets.UTF_8));
        } catch (Exception e) {
            Log.e(TAG, "cannot write " + f, e);
        }
    }
}
