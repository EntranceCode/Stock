$ErrorActionPreference = 'Stop'
$secret = Read-Host '请输入同花顺 API Key（输入不会显示）' -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try {
    $keyValue = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer).Trim()
    if ([string]::IsNullOrWhiteSpace($keyValue)) { throw 'API Key 不能为空。' }
    [Environment]::SetEnvironmentVariable('HITHINK_FINANCE_API_KEY', $keyValue, 'User')
    Write-Output '已保存到当前 Windows 用户环境变量，未写入项目文件。'
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    $keyValue = $null
    $secret.Dispose()
}
