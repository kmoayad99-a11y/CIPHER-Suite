using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Threading;
using Windows.Data.Pdf;
using Windows.Foundation;
using Windows.Graphics.Imaging;
using Windows.Storage.Streams;

[assembly: AssemblyTitle("CIPHER PDF Studio Thumbnail Handler")]
[assembly: AssemblyProduct("CIPHER PDF Studio")]
[assembly: AssemblyCompany("CIPHER PRO")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.8.0")]

namespace CipherPdfThumb
{
    public enum WTS_ALPHATYPE
    {
        WTSAT_UNKNOWN = 0,
        WTSAT_RGB = 1,
        WTSAT_ARGB = 2
    }

    [ComImport]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    [Guid("b824b49d-22ac-4161-ac8a-9916e8fa3f7f")]
    public interface IInitializeWithStream
    {
        void Initialize(IStream pstream, uint grfMode);
    }

    [ComImport]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    [Guid("e357fccd-a995-4576-b01f-234630154e96")]
    public interface IThumbnailProvider
    {
        void GetThumbnail(uint cx, out IntPtr phbmp, out WTS_ALPHATYPE pdwAlpha);
    }

    [ComVisible(true)]
    [ClassInterface(ClassInterfaceType.None)]
    [Guid("7F9B3A12-5C4E-4D89-B2E1-C1F3E7A90D42")]
    [ProgId("CipherPdfStudio.PdfThumbnailHandler")]
    public class PdfThumbnailHandler : IInitializeWithStream, IThumbnailProvider
    {
        private const long MaxPdfBytes = 250L * 1024L * 1024L;
        // Bound concurrent WinRT PDF decodes inside MTA (never acquired on an STA stack to prevent COM re-entrancy deadlocks!)
        private static readonly SemaphoreSlim RenderGate = new SemaphoreSlim(3, 3);
        private static readonly object LogoLock = new object();
        private static byte[] _cachedCroppedLogoPng;
        private static long _bytesSinceGc;
        private static int _countSinceGc;

        private IStream _stream;

        [StructLayout(LayoutKind.Sequential)]
        private struct BITMAPINFOHEADER
        {
            public uint biSize;
            public int biWidth;
            public int biHeight;
            public ushort biPlanes;
            public ushort biBitCount;
            public uint biCompression;
            public uint biSizeImage;
            public int biXPelsPerMeter;
            public int biYPelsPerMeter;
            public uint biClrUsed;
            public uint biClrImportant;
        }

        [DllImport("gdi32.dll", SetLastError = true)]
        private static extern IntPtr CreateDIBSection(
            IntPtr hdc, ref BITMAPINFOHEADER pbmi, uint iUsage,
            out IntPtr ppvBits, IntPtr hSection, uint dwOffset);

        public void Initialize(IStream pstream, uint grfMode)
        {
            ReleaseStream();
            if (pstream == null) throw new ArgumentNullException("pstream");
            _stream = pstream;
        }

        private void ReleaseStream()
        {
            IStream old = Interlocked.Exchange(ref _stream, null);
            if (old != null)
            {
                try { Marshal.ReleaseComObject(old); } catch { }
            }
        }

        public void GetThumbnail(uint cx, out IntPtr phbmp, out WTS_ALPHATYPE pdwAlpha)
        {
            phbmp = IntPtr.Zero;
            pdwAlpha = WTS_ALPHATYPE.WTSAT_ARGB;

            // Keep tiny 16-24px list/details icons crisp via DefaultIcon
            if (cx < 32)
            {
                ReleaseStream();
                Marshal.ThrowExceptionForHR(unchecked((int)0x80004005));
            }

            IStream stream = Interlocked.Exchange(ref _stream, null);
            if (stream == null)
                Marshal.ThrowExceptionForHR(unchecked((int)0x80004005));

            bool shouldGc = false;
            try
            {
                int size = (int)Math.Min(1024, cx);
                long copiedBytes;
                // Read COM IStream WITHOUT holding any gate (prevents STA COM RPC re-entrancy deadlock), then release handle immediately
                List<byte[]> chunks = ReadIStreamChunks(stream, out copiedBytes);
                try { Marshal.ReleaseComObject(stream); } catch { }
                stream = null;

                if (chunks == null || copiedBytes < 8)
                    Marshal.ThrowExceptionForHR(unchecked((int)0x80004005));

                using (Bitmap pageBmp = RenderFirstPageOnMta(chunks, size))
                {
                    chunks.Clear();
                    chunks = null;
                    if (pageBmp == null)
                        Marshal.ThrowExceptionForHR(unchecked((int)0x80004005));

                    using (Bitmap finalBmp = ComposeThumbnail(pageBmp, size))
                    {
                        phbmp = BitmapToPremultipliedDIB(finalBmp);
                        if (phbmp == IntPtr.Zero)
                            Marshal.ThrowExceptionForHR(unchecked((int)0x80004005));
                        pdwAlpha = WTS_ALPHATYPE.WTSAT_ARGB;
                    }
                }

                if (copiedBytes > 0)
                {
                    long totalMem = Interlocked.Add(ref _bytesSinceGc, copiedBytes);
                    int cnt = Interlocked.Increment(ref _countSinceGc);
                    if (totalMem >= 24L * 1024L * 1024L || cnt >= 10)
                    {
                        Interlocked.Exchange(ref _bytesSinceGc, 0);
                        Interlocked.Exchange(ref _countSinceGc, 0);
                        shouldGc = true;
                    }
                }
            }
            catch (COMException)
            {
                throw;
            }
            catch
            {
                Marshal.ThrowExceptionForHR(unchecked((int)0x80004005));
            }
            finally
            {
                if (stream != null)
                {
                    try { Marshal.ReleaseComObject(stream); } catch { }
                }
                if (shouldGc)
                {
                    try { GC.Collect(2, GCCollectionMode.Optimized, false); } catch { }
                }
            }
        }

        private static List<byte[]> ReadIStreamChunks(IStream pstream, out long totalBytes)
        {
            totalBytes = 0;
            try
            {
                try { pstream.Seek(0, 0, IntPtr.Zero); } catch { }

                // Optional quick size guard; never abort if Stat() fails or returns 0 (OneDrive / virtual streams)
                try
                {
                    System.Runtime.InteropServices.ComTypes.STATSTG stat;
                    pstream.Stat(out stat, 1);
                    if (stat.cbSize > MaxPdfBytes)
                        return null;
                }
                catch { }

                var chunks = new List<byte[]>();
                byte[] scratch = new byte[65536];
                IntPtr pcbRead = Marshal.AllocCoTaskMem(4);
                try
                {
                    while (true)
                    {
                        pstream.Read(scratch, scratch.Length, pcbRead);
                        int read = Marshal.ReadInt32(pcbRead);
                        if (read <= 0) break;
                        totalBytes += read;
                        if (totalBytes > MaxPdfBytes)
                            return null;
                        byte[] piece = new byte[read];
                        System.Buffer.BlockCopy(scratch, 0, piece, 0, read);
                        chunks.Add(piece);
                    }
                }
                finally
                {
                    Marshal.FreeCoTaskMem(pcbRead);
                }
                return totalBytes >= 8 ? chunks : null;
            }
            catch
            {
                return null;
            }
        }

        private static Bitmap RenderFirstPageOnMta(List<byte[]> chunks, int targetCx)
        {
            // Run 100% of WinRT calls on MTA so Completed callbacks never deadlock an Explorer STA thread
            if (Thread.CurrentThread.GetApartmentState() == ApartmentState.MTA)
                return RenderFirstPageCore(chunks, targetCx);

            Bitmap result = null;
            var t = new Thread(() => { result = RenderFirstPageCore(chunks, targetCx); });
            t.IsBackground = true;
            t.SetApartmentState(ApartmentState.MTA);
            t.Start();
            if (!t.Join(16000))
                return null;
            return result;
        }

        private static T WaitOp<T>(IAsyncOperation<T> op, int timeoutMs)
        {
            using (var ev = new ManualResetEventSlim(false))
            {
                op.Completed = (info, status) => ev.Set();
                if (op.Status == AsyncStatus.Started)
                    ev.Wait(timeoutMs);
                if (op.Status != AsyncStatus.Completed)
                    return default(T);
                return op.GetResults();
            }
        }

        private static bool WaitAction(IAsyncAction act, int timeoutMs)
        {
            using (var ev = new ManualResetEventSlim(false))
            {
                act.Completed = (info, status) => ev.Set();
                if (act.Status == AsyncStatus.Started)
                    ev.Wait(timeoutMs);
                if (act.Status != AsyncStatus.Completed)
                    return false;
                act.GetResults();
                return true;
            }
        }

        private static Bitmap RenderFirstPageCore(List<byte[]> chunks, int targetCx)
        {
            bool gateHeld = false;
            PdfDocument doc = null;
            try
            {
                gateHeld = RenderGate.Wait(15000);
                if (!gateHeld)
                    return null;
                using (var ras = new InMemoryRandomAccessStream())
                {
                    var outStm = ras.GetOutputStreamAt(0);
                    using (var writer = new DataWriter(outStm))
                    {
                        for (int i = 0; i < chunks.Count; i++)
                        {
                            writer.WriteBytes(chunks[i]);
                            if (writer.UnstoredBufferLength >= 512 * 1024)
                                WaitOp(writer.StoreAsync(), 8000);
                        }
                        if (writer.UnstoredBufferLength > 0)
                            WaitOp(writer.StoreAsync(), 8000);
                        WaitOp(writer.FlushAsync(), 8000);
                        writer.DetachStream();
                    }

                    ras.Seek(0);
                    try { doc = WaitOp(PdfDocument.LoadFromStreamAsync(ras), 12000); } catch { doc = null; }
                    if (doc == null)
                    {
                        try
                        {
                            ras.Seek(0);
                            doc = WaitOp(PdfDocument.LoadFromStreamAsync(ras, ""), 10000);
                        }
                        catch { doc = null; }
                    }
                    if (doc == null || doc.PageCount == 0)
                        return null;

                    using (PdfPage page = doc.GetPage(0))
                    {
                        double pw = Math.Max(1.0, page.Size.Width);
                        double ph = Math.Max(1.0, page.Size.Height);
                        double maxDim = Math.Max(pw, ph);
                        double scale = Math.Min(2.0, (targetCx * 1.25) / maxDim);
                        uint dw = (uint)Math.Max(16, Math.Min(1024, Math.Round(pw * scale)));
                        uint dh = (uint)Math.Max(16, Math.Min(1024, Math.Round(ph * scale)));

                        var opts = new PdfPageRenderOptions();
                        opts.DestinationWidth = dw;
                        opts.DestinationHeight = dh;
                        opts.BitmapEncoderId = BitmapEncoder.BmpEncoderId;

                        using (var outRas = new InMemoryRandomAccessStream())
                        {
                            if (!WaitAction(page.RenderToStreamAsync(outRas, opts), 12000))
                                return null;
                            ulong outSize = outRas.Size;
                            if (outSize == 0 || outSize > 32UL * 1024UL * 1024UL)
                                return null;
                            outRas.Seek(0);
                            byte[] imgBytes = new byte[(int)outSize];
                            using (var reader = new DataReader(outRas.GetInputStreamAt(0)))
                            {
                                uint loaded = WaitOp(reader.LoadAsync((uint)outSize), 6000);
                                if (loaded < (uint)outSize)
                                    return null;
                                reader.ReadBytes(imgBytes);
                            }
                            using (var ms = new MemoryStream(imgBytes))
                            using (var tmp = new Bitmap(ms))
                            {
                                return new Bitmap(tmp);
                            }
                        }
                    }
                }
            }
            catch
            {
                return null;
            }
            finally
            {
                if (doc != null)
                {
                    try { Marshal.FinalReleaseComObject(doc); } catch { }
                }
                if (gateHeld)
                {
                    try { RenderGate.Release(); } catch { }
                }
            }
        }

        private static Bitmap ComposeThumbnail(Bitmap pageBmp, int cx)
        {
            var canvas = new Bitmap(cx, cx, PixelFormat.Format32bppPArgb);
            using (var g = Graphics.FromImage(canvas))
            {
                g.Clear(Color.Transparent);
                g.SmoothingMode = SmoothingMode.HighQuality;
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                g.CompositingQuality = CompositingQuality.HighQuality;

                float pad = Math.Max(2.5f, cx * 0.042f);
                float availW = cx - pad * 2f;
                float availH = cx - pad * 2f;
                float aspect = (float)pageBmp.Width / Math.Max(1f, (float)pageBmp.Height);
                float drawW, drawH;
                if (aspect >= 1f)
                {
                    drawW = availW;
                    drawH = drawW / aspect;
                    if (drawH > availH) { drawH = availH; drawW = drawH * aspect; }
                }
                else
                {
                    drawH = availH;
                    drawW = drawH * aspect;
                    if (drawW > availW) { drawW = availW; drawH = drawW / aspect; }
                }

                float x = (cx - drawW) * 0.5f;
                float y = (cx - drawH) * 0.5f;
                float rad = Math.Max(2f, cx * 0.032f);

                using (var shOuter = RoundedRect(new RectangleF(x + 0.5f, y + Math.Max(2f, cx * 0.016f), drawW, drawH), rad))
                using (var shBrush = new SolidBrush(Color.FromArgb(48, 0, 0, 0)))
                {
                    g.FillPath(shBrush, shOuter);
                }

                using (var clipPath = RoundedRect(new RectangleF(x, y, drawW, drawH), rad))
                {
                    using (var paperBrush = new SolidBrush(Color.White))
                        g.FillPath(paperBrush, clipPath);

                    var state = g.Save();
                    g.SetClip(clipPath);
                    g.DrawImage(pageBmp, new RectangleF(x, y, drawW, drawH));
                    g.Restore(state);

                    using (var borderPen = new Pen(Color.FromArgb(145, 165, 174, 170), Math.Max(1f, cx * 0.007f)))
                        g.DrawPath(borderPen, clipPath);
                }

                // Bottom-right CIPHER PRO circular seal
                float diam = Math.Max(15f, cx * 0.275f);
                float margin = Math.Max(1.5f, cx * 0.022f);
                float bx = Math.Min(cx - diam - margin, x + drawW - diam * 0.72f);
                float by = Math.Min(cx - diam - margin, y + drawH - diam * 0.74f);
                bx = Math.Max(margin, bx);
                by = Math.Max(margin, by);

                using (var bsh = new SolidBrush(Color.FromArgb(115, 0, 0, 0)))
                    g.FillEllipse(bsh, bx, by + Math.Max(1.2f, cx * 0.012f), diam, diam);
                using (var bg = new SolidBrush(Color.FromArgb(255, 15, 15, 14)))
                    g.FillEllipse(bg, bx, by, diam, diam);

                using (Bitmap cp = LoadCroppedLogoCopy())
                {
                    if (cp != null)
                    {
                        float maxInner = diam * 0.72f;
                        float cpAspect = (float)cp.Width / Math.Max(1f, (float)cp.Height);
                        float iw = cpAspect >= 1f ? maxInner : maxInner * cpAspect;
                        float ih = cpAspect >= 1f ? maxInner / cpAspect : maxInner;
                        float ix = bx + (diam - iw) * 0.5f;
                        float iy = by + (diam - ih) * 0.5f;
                        g.DrawImage(cp, new RectangleF(ix, iy, iw, ih));
                    }
                }

                float ringW = Math.Max(1.4f, diam * 0.052f);
                using (var ring = new Pen(Color.FromArgb(255, 22, 198, 138), ringW))
                    g.DrawEllipse(ring, bx + ringW * 0.5f, by + ringW * 0.5f, diam - ringW, diam - ringW);
            }
            return canvas;
        }

        private static Bitmap LoadCroppedLogoCopy()
        {
            try
            {
                byte[] pngBytes = _cachedCroppedLogoPng;
                if (pngBytes == null)
                {
                    lock (LogoLock)
                    {
                        if (_cachedCroppedLogoPng == null)
                        {
                            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("cipher_logo_dark.png"))
                            {
                                if (s != null)
                                {
                                    using (var raw = new Bitmap(s))
                                    using (var cropped = TrimTransparent(raw))
                                    using (var ms = new MemoryStream())
                                    {
                                        cropped.Save(ms, ImageFormat.Png);
                                        _cachedCroppedLogoPng = ms.ToArray();
                                    }
                                }
                            }
                        }
                        pngBytes = _cachedCroppedLogoPng;
                    }
                }
                if (pngBytes == null || pngBytes.Length == 0) return null;
                using (var ms = new MemoryStream(pngBytes))
                using (var tmp = new Bitmap(ms))
                    return new Bitmap(tmp);
            }
            catch
            {
                return null;
            }
        }

        private static Bitmap TrimTransparent(Bitmap src)
        {
            int w = src.Width, h = src.Height;
            int minX = w, minY = h, maxX = -1, maxY = -1;
            for (int y = 0; y < h; y++)
            {
                for (int x = 0; x < w; x++)
                {
                    if (src.GetPixel(x, y).A > 12)
                    {
                        if (x < minX) minX = x;
                        if (y < minY) minY = y;
                        if (x > maxX) maxX = x;
                        if (y > maxY) maxY = y;
                    }
                }
            }
            if (maxX < minX || maxY < minY)
                return new Bitmap(src);
            var rect = new Rectangle(minX, minY, maxX - minX + 1, maxY - minY + 1);
            return src.Clone(rect, PixelFormat.Format32bppArgb);
        }

        private static GraphicsPath RoundedRect(RectangleF r, float radius)
        {
            float d = Math.Min(radius * 2f, Math.Min(r.Width, r.Height));
            var path = new GraphicsPath();
            if (d <= 0.5f)
            {
                path.AddRectangle(r);
                return path;
            }
            path.AddArc(r.X, r.Y, d, d, 180, 90);
            path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        private static IntPtr BitmapToPremultipliedDIB(Bitmap bmp)
        {
            int w = bmp.Width;
            int h = bmp.Height;
            var bmi = new BITMAPINFOHEADER
            {
                biSize = (uint)Marshal.SizeOf(typeof(BITMAPINFOHEADER)),
                biWidth = w,
                biHeight = -h, // top-down 32bpp DIB
                biPlanes = 1,
                biBitCount = 32,
                biCompression = 0 // BI_RGB
            };
            IntPtr bits;
            IntPtr hbm = CreateDIBSection(IntPtr.Zero, ref bmi, 0, out bits, IntPtr.Zero, 0);
            if (hbm == IntPtr.Zero || bits == IntPtr.Zero)
                return IntPtr.Zero;

            var rect = new Rectangle(0, 0, w, h);
            BitmapData data = bmp.LockBits(rect, ImageLockMode.ReadOnly, PixelFormat.Format32bppPArgb);
            try
            {
                int rowBytes = w * 4;
                byte[] line = new byte[rowBytes];
                for (int y = 0; y < h; y++)
                {
                    IntPtr src = IntPtr.Add(data.Scan0, y * data.Stride);
                    IntPtr dst = IntPtr.Add(bits, y * rowBytes);
                    Marshal.Copy(src, line, 0, rowBytes);
                    Marshal.Copy(line, 0, dst, rowBytes);
                }
            }
            finally
            {
                bmp.UnlockBits(data);
            }
            return hbm;
        }
    }
}
