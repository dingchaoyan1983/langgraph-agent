param([Parameter(Mandatory = $true)][string]$Out)
Add-Type -AssemblyName System.Speech
$lines = Get-Content -Encoding UTF8 "$PSScriptRoot\say.txt" | Where-Object { $_.Trim() -ne "" }
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$i = 1
foreach ($line in $lines) {
    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $synth.SelectVoice("Microsoft Huihui Desktop")
    $synth.SetOutputToWaveFile("$Out\sample$i.wav", $fmt)
    $synth.Speak($line)
    $synth.Dispose()
    "wrote sample$i.wav"
    $i++
}
