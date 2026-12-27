using System;
using System.IO;
using System.Diagnostics;
using System.Windows.Forms;

class Launcher {
    [STAThread]
    static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        bool check = args.Length == 1 && args[0] == "--check";
        try {
            foreach (string file in new [] {"启动.bat", "gui.py", "find_python.bat"})
                if (!File.Exists(Path.Combine(root, file)))
                    throw new FileNotFoundException("请将启动器放在脚本目录，缺少 " + file);
            var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "cmd.exe"),
                "/d /c .\\启动.bat launcher" + (check ? " check" : ""));
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            using (var process = Process.Start(info)) {
                process.WaitForExit();
                if (process.ExitCode != 0)
                    throw new Exception("启动失败，请运行启动.bat 查看详细信息。");
            }
            return 0;
        } catch (Exception ex) {
            if (!check) MessageBox.Show(ex.Message, "阴阳师助手", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}