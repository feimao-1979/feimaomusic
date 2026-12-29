# 注册「肥猫music」的 Windows 应用标识（AppUserModelID）。
# 在与 pythonw 进程一致的 AppUserModelID 的「开始菜单」快捷方式上设置猫猫图标，
# 任务栏就会显示肥猫猫图标和“肥猫music”，而不是 Python 图标。
param(
    [string]$Target = "D:\musicdl\start_feimao_music.bat",
    [string]$Icon = "D:\musicdl\assets\feimao-studio.ico",
    [string]$WorkDir = "D:\musicdl",
    [string]$AppId = "FeiMao.Music.Desktop",
    [string]$Name = "肥猫music"
)

$ErrorActionPreference = "Stop"

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

[ComImport, Guid("00021401-0000-0000-C000-000000000046")]
public class FeiMaoShellLink {}

[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
public interface IFeiMaoShellLinkW {
    void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszFile, int cchMaxPath, IntPtr pfd, int fFlags);
    void GetIDList(out IntPtr ppidl);
    void SetIDList(IntPtr pidl);
    void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszName, int cchMaxName);
    void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
    void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszDir, int cchMaxPath);
    void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
    void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszArgs, int cchMaxPath);
    void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
    void GetHotkey(out short pwHotkey);
    void SetHotkey(short wHotkey);
    void GetShowCmd(out int piShowCmd);
    void SetShowCmd(int iShowCmd);
    void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] System.Text.StringBuilder pszIconPath, int cchIconPath, out int piIcon);
    void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
    void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, int dwReserved);
    void Resolve(IntPtr hwnd, int fFlags);
    void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
}

[StructLayout(LayoutKind.Sequential)]
public struct FeiMaoPropertyKey {
    public Guid fmtid;
    public uint pid;
}

[StructLayout(LayoutKind.Explicit, Size = 24)]
public struct FeiMaoPropVariant {
    [FieldOffset(0)] public ushort vt;
    [FieldOffset(8)] public IntPtr ptrVal;
}

[ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
public interface IFeiMaoPropertyStore {
    void GetCount(out uint cProps);
    void GetAt(uint iProp, out FeiMaoPropertyKey pkey);
    void GetValue(ref FeiMaoPropertyKey key, out FeiMaoPropVariant pv);
    void SetValue(ref FeiMaoPropertyKey key, ref FeiMaoPropVariant pv);
    void Commit();
}

public static class FeiMaoShortcut {
    public static void Create(string lnkPath, string target, string args, string workDir,
                              string iconPath, string appId, string displayName) {
        IFeiMaoShellLinkW link = (IFeiMaoShellLinkW)new FeiMaoShellLink();
        link.SetPath(target);
        link.SetArguments(args ?? "");
        link.SetWorkingDirectory(workDir ?? "");
        link.SetIconLocation(iconPath, 0);

        IFeiMaoPropertyStore store = (IFeiMaoPropertyStore)link;
        FeiMaoPropertyKey keyId = new FeiMaoPropertyKey();
        keyId.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");
        keyId.pid = 5;  // PKEY_AppUserModel_ID
        FeiMaoPropVariant pvId = new FeiMaoPropVariant();
        pvId.vt = 31;   // VT_LPWSTR
        pvId.ptrVal = Marshal.StringToCoTaskMemUni(appId);
        store.SetValue(ref keyId, ref pvId);

        FeiMaoPropertyKey keyName = new FeiMaoPropertyKey();
        keyName.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");
        keyName.pid = 4;  // PKEY_AppUserModel_RelaunchDisplayNameResource
        FeiMaoPropVariant pvName = new FeiMaoPropVariant();
        pvName.vt = 31;
        pvName.ptrVal = Marshal.StringToCoTaskMemUni(displayName);
        store.SetValue(ref keyName, ref pvName);

        store.Commit();

        IPersistFile file = (IPersistFile)link;
        file.Save(lnkPath, true);

        Marshal.FreeCoTaskMem(pvId.ptrVal);
        Marshal.FreeCoTaskMem(pvName.ptrVal);
    }
}
"@

$startMenu = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$lnk = Join-Path $startMenu ("{0}.lnk" -f $Name)
if (-not (Test-Path $startMenu)) { New-Item -ItemType Directory -Path $startMenu -Force | Out-Null }
[FeiMaoShortcut]::Create($lnk, $Target, "", $WorkDir, $Icon, $AppId, $Name)
Write-Output ("Created: {0}" -f $lnk)
