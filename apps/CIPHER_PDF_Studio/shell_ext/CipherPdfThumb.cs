using System;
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
using Windows.Storage.Streams;

[assembly: AssemblyTitle("CIPHER PDF Studio Thumbnail Handler")]
[assembly: AssemblyProduct("CIPHER PDF Studio")]
[assembly: AssemblyCompany("CIPHER PRO")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.7.0")]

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
        private const long MaxPdfBytes = 200L * 1024L * 1024L;
        private static readonly object LogoLock = new object();
        private static byte[] _cachedCroppedLogoPng;
        private byte[] _pdfBytes;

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
            _pdfBytes = null;
            if (pstream == null) throw new ArgumentNullException("pstream");
            try
            {
                System.Runtime.InteropServices.ComTypes.STATSTG stat;
                pstream.Stat(out stat, 1); // STATFLAG_NONAME
                if (stat.cbSize <= 8 || stat.cbSize > MaxPdfBytes)
                    return;

                int initCap = (int)Math.Min(stat.cbSize, 8L * 1024L * 1024L);
                using (var ms = new MemoryStream(initCap))
                {
                    byte[] buf = new byte[65536];
                    IntPtr pcbRead = Marshal.AllocCoTaskMem(4);
                    try
                    {
                        while (true)
                        {
                            pstream.Read(buf, buf.Length, pcbRead);
                            int read = Marshal.ReadInt32(pcbRead);
                            if (read <= 0) break;
                            ms.Write(buf, 0, read);
                            if (ms.Length > MaxPdfBytes) return;
                        }
                    }
                    finally
                    {
                        Marshal.FreeCoTaskMem(pcbRead);
                    }
                    _pdfBytes = ms.ToArray();
                }
            }
            catch
            {
                _pdfBytes = null;
            }
        }

        public void GetThumbnail(uint cx, out IntPtr phbmp, out WTS_ALPHATYPE pdwAlpha)
        {
            phbmp = IntPtr.Zero;
            pdwAlpha = WTS_ALPHATYPE.WTSAT_ARGB;

            // Keep tiny 16-24px list/details icons crisp via DefaultIcon
            if (cx < 32 || _pdfBytes == null || _pdfBytes.Length < 8)
                Marshal.ThrowExceptionForHR(unchecked((int)0x80004005));

            byte[] pdfData = _pdfBytes;
            _pdfBytes = null;

            int size = (int)Math.Min(1024, cx);
            using (Bitmap pageBmp = RenderFirstPage(pdfData, size))
            {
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

        private static Bitmap RenderFirstPage(byte[] pdfBytes, int targetCx)
        {
            try
            {
                using (var ras = new InMemoryRandomAccessStream())
                {
                    using (var writer = new DataWriter(ras.GetOutputStreamAt(0)))
                    {
                        writer.WriteBytes(pdfBytes);
                        WaitOp(writer.StoreAsync(), 5000);
                        WaitOp(writer.FlushAsync(), 5000);
                        writer.DetachStream();
                    }
                    ras.Seek(0);

                    PdfDocument doc = WaitOp(PdfDocument.LoadFromStreamAsync(ras), 8000);
                    if (doc == null || doc.PageCount == 0)
                        return null;

                    using (PdfPage page = doc.GetPage(0))
                    {
                        double pw = Math.Max(1.0, page.Size.Width);
                        double ph = Math.Max(1.0, page.Size.Height);
                        double maxDim = Math.Max(pw, ph);
                        double scale = Math.Min(2.0, (targetCx * 1.25) / maxDim);
                        uint dw = (uint)Math.Max(16, Math.Min(1280, Math.Round(pw * scale)));
                        uint dh = (uint)Math.Max(16, Math.Min(1280, Math.Round(ph * scale)));

                        var opts = new PdfPageRenderOptions();
                        opts.DestinationWidth = dw;
                        opts.DestinationHeight = dh;

                        using (var outRas = new InMemoryRandomAccessStream())
                        {
                            if (!WaitAction(page.RenderToStreamAsync(outRas, opts), 8000))
                                return null;
                            ulong outSize = outRas.Size;
                            if (outSize == 0 || outSize > 32UL * 1024UL * 1024UL)
                                return null;
                            outRas.Seek(0);
                            byte[] imgBytes = new byte[(int)outSize];
                            using (var reader = new DataReader(outRas.GetInputStreamAt(0)))
                            {
                                WaitOp(reader.LoadAsync((uint)outSize), 5000);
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

                // Subtle dual-layer shadow so white pages stand out in both Light & Dark Mode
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

                // Bottom-right CIPHER PRO circular seal (mirrors CIPHER PDF Studio app icon badge)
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
