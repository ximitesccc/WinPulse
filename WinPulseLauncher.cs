using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class WinPulseLauncher
{
    [STAThread]
    private static void Main()
    {
        Application.EnableVisualStyles();
        string root = Path.GetDirectoryName(Application.ExecutablePath);
        string pythonw = Path.Combine(root, @".venv\Scripts\pythonw.exe");
        string script = Path.Combine(root, "launch_winpulse.pyw");

        if (!File.Exists(pythonw))
        {
            MessageBox.Show(
                "找不到本地 Python 环境：\n" + pythonw +
                "\n\n请先创建 .venv 并安装 requirements.txt。",
                "WinPulse 启动失败",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return;
        }
        if (!File.Exists(script))
        {
            MessageBox.Show(
                "找不到启动脚本：\n" + script,
                "WinPulse 启动失败",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return;
        }

        try
        {
            var info = new ProcessStartInfo
            {
                FileName = pythonw,
                Arguments = "\"" + script + "\"",
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            };
            Process.Start(info);
        }
        catch (Exception ex)
        {
            MessageBox.Show(
                "无法启动 WinPulse：\n" + ex.Message,
                "WinPulse 启动失败",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
        }
    }
}
