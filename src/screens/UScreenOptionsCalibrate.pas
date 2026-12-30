{* UltraStar Deluxe - Karaoke Game
 *
 * UltraStar Deluxe is the legal property of its developers, whose names
 * are too numerous to list here. Please refer to the COPYRIGHT
 * file distributed with this source distribution.
 *
 * This program is free software; you can redistribute it and/or
 * modify it under the terms of the GNU General Public License
 * as published by the Free Software Foundation; either version 2
 * of the License, or (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program; see the file COPYING. If not, write to
 * the Free Software Foundation, Inc., 51 Franklin Street, Fifth Floor,
 * Boston, MA 02110-1301, USA.
 *}

unit UScreenOptionsCalibrate;

{*
 * Measures the delay of the microphones with taps on them, at the pace of
 * clicks (what is heard) and of a mark crossing a line (what is seen).
 *
 * The clicks are played like a song and the taps are compared with the same
 * clock the notes are scored with, so everything between the game and the
 * microphone counts: sound system, television, radio and computer.
 *
 * With the clicks the microphone delay is found. The difference between
 * hearing and seeing is the audio/video delay.
 *}

interface

{$IFDEF FPC}
  {$MODE Delphi}
{$ENDIF}

{$I switches.inc}

uses
  UBeatTimer,
  UIni,
  UMenu,
  UMusic,
  UPath,
  UThemes,
  UTime,
  sdl2;

const
  CAL_BEATS    = 16;    // beats of each step
  CAL_LEAD_IN  = 3;     // the first ones are only to get into the rhythm
  CAL_START_MS = 2000;  // time of the first beat
  CAL_BEAT_MS  = 800;
  CAL_EARLY_MS = 250;   // a tap this much before a beat still belongs to it

type
  TCalStep = (csSound, csPicture);

  TCalResult = record
    Valid:  boolean;
    Delay:  integer;  // ms, median
    Spread: integer;  // ms, half of the taps are this close to it
    Count:  integer;  // taps used
  end;

  TCalClock = class(TSyncSource)
    function GetClock(): real; override;
  end;

  TScreenOptionsCalibrate = class(TOptionsMenu)
    private
      Running: boolean;
      Step:    TCalStep;
      Clock:   TLyricsState;
      Source:  TCalClock;
      Delays:  array[TCalStep, 0..IMaxPlayerCount-1, 0..CAL_BEATS-1] of single;
      Peaks:   array[TCalStep, 0..IMaxPlayerCount-1, 0..CAL_BEATS-1] of single; // 0 = no tap
      Results: array[TCalStep, 0..IMaxPlayerCount-1] of TCalResult;
      HasNew:  boolean;
      NewMic, NewAV: integer;
      Saved:   boolean;

      StatusText, NewText: integer;
      PlayerText: array[0..IMaxPlayerCount-1] of integer;
      PanelX, PanelY, PanelW: single;

      procedure StartStep(NewStep: TCalStep);
      procedure StopStep;
      procedure ReadTaps;
      procedure Evaluate;
      procedure UpdateTexts;
      procedure Save;
      procedure Leave;
      function WriteTrack(Clicks: boolean): IPath;

    protected
      procedure LoadWidgets; override;

    public
      constructor Create; override;
      destructor Destroy; override;
      function ParseInput(PressedKey: cardinal; CharCode: UCS4Char; PressedDown: boolean): boolean; override;
      procedure OnShow; override;
      procedure OnHide; override;
      function Draw: boolean; override;
      function DrawFG: boolean; override;
      // time of the running step in ms, as the song time of the game
      function StepTime: real;
      property IsRunning: boolean read Running;
  end;

implementation

uses
  Classes,
  Math,
  SysUtils,
  UCommon,
  UGraphic,
  ULanguage,
  ULog,
  UMicTaps,
  UNote,
  URenderer,
  UText;

const
  // The game looks for the note in the last 4096 samples (85 ms), whose middle
  // is 43 ms old, and does so once per drawn frame (8 ms late on average).
  // The microphone delay has to include it.
  ANALYSIS_MS   = 50;
  MIN_TAPS      = 6;    // fewer are not a measurement
  OUTLIER_MS    = 70;   // taps further from the median are left out
  MAX_SPREAD_MS = 40;
  MIN_AV_MS     = 30;   // smaller differences are only the hand
  ROUND_MS      = 10;   // the options go in steps of 10 ms
  SAMPLE_RATE   = 44100;

  iSound   = 0;
  iPicture = 1;
  iSave    = 2;
  iBack    = 3;

function TCalClock.GetClock(): real;
begin
  Result := AudioPlayback.Position;
end;

function RoundTo10(Value: real): integer;
begin
  Result := Round(Value / ROUND_MS) * ROUND_MS;
end;

constructor TScreenOptionsCalibrate.Create;
var
  I: integer;
begin
  inherited Create;
  Clock := TLyricsState.Create;
  Source := TCalClock.Create;
  Description := Language.Translate('SING_OPTIONS_CALIBRATE_DESC');
  WhereAmI := Language.Translate('SING_OPTIONS_CALIBRATE_WHEREAMI');
  Load;

  // the measurement goes below the buttons, and below it the way back with
  // the delays next to it
  PanelX := Button[0].X;
  PanelW := Button[0].W;
  PanelY := ScrollArea.Y + ScrollArea.H + 14;
  Button[High(Button)].Y := Theme.OptionsSub.Area.Y + Theme.OptionsSub.Area.H +
    Theme.OptionsSub.ButtonBackVSpacing;
  StatusText := AddText(PanelX, PanelY, PanelW, 0, ftRegular, 0, 20, 1, 1, 1, 0, '', false, 0, 0, false);
  for I := 0 to IMaxPlayerCount - 1 do
    PlayerText[I] := AddText(PanelX + 24, PanelY + 56 + I * 22, PanelW - 24, 0, ftRegular, 0, 18, 1, 1, 1, 0,
      '', false, 0, 0, false);
  NewText := AddText(PanelX + Button[High(Button)].W + 16, Button[High(Button)].Y + 6,
    PanelW - Button[High(Button)].W - 16, 0, ftBold, 0, 20, 1, 1, 1, 0, '', false, 0, 0, false);
end;

destructor TScreenOptionsCalibrate.Destroy;
begin
  Clock.Free;
  Source.Free;
  inherited;
end;

procedure TScreenOptionsCalibrate.LoadWidgets;
begin
  AddButton('SING_OPTIONS_CALIBRATE_SOUND');
  AddButton('SING_OPTIONS_CALIBRATE_PICTURE');
  AddButton('SING_OPTIONS_CALIBRATE_SAVE');
end;

procedure TScreenOptionsCalibrate.OnShow;
begin
  inherited;
  Running := false;
  HasNew := false;
  Saved := false;
  FillChar(Peaks, SizeOf(Peaks), 0);
  FillChar(Delays, SizeOf(Delays), 0);
  FillChar(Results, SizeOf(Results), 0);
  Interaction := 0;
  SoundLib.PauseBgMusic;
  UpdateTexts;
end;

procedure TScreenOptionsCalibrate.OnHide;
begin
  inherited;
  StopStep;
end;

function TScreenOptionsCalibrate.ParseInput(PressedKey: cardinal; CharCode: UCS4Char; PressedDown: boolean): boolean;
begin
  Result := true;
  if not PressedDown then
    Exit;

  if PressedKey = SDLK_Q then
  begin
    Result := false;
    Exit;
  end;

  if Running then
  begin
    case PressedKey of
      SDLK_ESCAPE, SDLK_BACKSPACE, SDLK_RETURN:
        begin
          StopStep;
          Evaluate;
          UpdateTexts;
        end;
    end;
    Exit;
  end;

  case PressedKey of
    SDLK_ESCAPE, SDLK_BACKSPACE:
      Leave;
    SDLK_RETURN:
      case SelInteraction of
        iSound:   StartStep(csSound);
        iPicture: StartStep(csPicture);
        iSave:    Save;
        iBack:    Leave;
      end;
    SDLK_DOWN, SDLK_RIGHT:
      InteractNext;
    SDLK_UP, SDLK_LEFT:
      InteractPrev;
  end;
end;

procedure TScreenOptionsCalibrate.Leave;
begin
  AudioPlayback.PlaySound(SoundLib.Back);
  SoundLib.StartBgMusic;
  FadeTo(@ScreenOptionsGame);
end;

// the clicks as a sound file, to play them exactly like a song (without
// clicks it only keeps the time)
function TScreenOptionsCalibrate.WriteTrack(Clicks: boolean): IPath;
const
  CLICK_SAMPLES = SAMPLE_RATE * 25 div 1000;
var
  Samples: array of smallint;
  Header: array[0..10] of longword;
  Stream: TFileStream;
  FileName: string;
  Beat, I, First: integer;
begin
  SetLength(Samples, SAMPLE_RATE * ((CAL_START_MS + CAL_BEATS * CAL_BEAT_MS) div 1000 + 1));
  if Clicks then
    for Beat := 0 to CAL_BEATS - 1 do
    begin
      First := Round((CAL_START_MS + Beat * CAL_BEAT_MS) * (SAMPLE_RATE / 1000));
      for I := 0 to CLICK_SAMPLES - 1 do
        Samples[First + I] := Round(28000 * Exp(-I / (SAMPLE_RATE * 0.005)) *
          Cos(2 * Pi * 1500 * I / SAMPLE_RATE));
    end;

  Header[0] := $46464952;                                  // RIFF
  Header[1] := 36 + Length(Samples) * SizeOf(smallint);
  Header[2] := $45564157;                                  // WAVE
  Header[3] := $20746D66;                                  // fmt
  Header[4] := 16;
  Header[5] := 1 or (1 shl 16);                            // PCM, mono
  Header[6] := SAMPLE_RATE;
  Header[7] := SAMPLE_RATE * SizeOf(smallint);
  Header[8] := SizeOf(smallint) or (16 shl 16);
  Header[9] := $61746164;                                  // data
  Header[10] := Length(Samples) * SizeOf(smallint);

  if Clicks then
    FileName := 'usdx-calibrate-clicks.wav'
  else
    FileName := 'usdx-calibrate-silence.wav';
  FileName := IncludeTrailingPathDelimiter(GetTempDir) + FileName;
  Stream := TFileStream.Create(FileName, fmCreate);
  try
    Stream.WriteBuffer(Header, SizeOf(Header));
    Stream.WriteBuffer(Samples[0], Length(Samples) * SizeOf(smallint));
  finally
    Stream.Free;
  end;
  Result := Path(FileName);
end;

procedure TScreenOptionsCalibrate.StartStep(NewStep: TCalStep);
var
  P, Beat: integer;
  Opened: boolean;
begin
  StopStep;
  Step := NewStep;
  Saved := false;
  HasNew := false;
  for P := 0 to IMaxPlayerCount - 1 do
  begin
    Results[Step, P].Valid := false;
    Results[Step, P].Count := 0;
    for Beat := 0 to CAL_BEATS - 1 do
      Peaks[Step, P, Beat] := 0;
  end;

  try
    Opened := AudioPlayback.Open(WriteTrack(Step = csSound), nil);
  except
    on E: Exception do
    begin
      Log.LogError('Could not write the clicks: ' + E.Message, 'Calibrate');
      Opened := false;
    end;
  end;
  if not Opened then
  begin
    ScreenPopupError.ShowPopup(Language.Translate('SING_OPTIONS_CALIBRATE_ERROR'));
    Exit;
  end;

  PlayersPlay := IPlayersVals[Ini.Players];
  MicTapsTiming(true);
  AudioInput.CaptureStart;

  Clock.Reset;
  Clock.SetSyncSource(Source);
  Clock.Start(true);
  AudioPlayback.SetVolume(1.0);
  AudioPlayback.Play;
  Running := true;
  UpdateTexts;
end;

procedure TScreenOptionsCalibrate.StopStep;
begin
  if not Running then
    Exit;
  Running := false;
  AudioInput.CaptureStop;
  MicTapsTiming(false);
  AudioPlayback.Stop;
  AudioPlayback.Close;
  Clock.Stop;
  Clock.SetSyncSource(nil);
end;

function TScreenOptionsCalibrate.StepTime: real;
begin
  if Running then
    Result := Clock.GetCurrentTime * 1000
  else
    Result := 0;
end;

procedure TScreenOptionsCalibrate.ReadTaps;
var
  Tap: TMicTapTime;
  Now, TapTime: real;
  Beat: integer;
begin
  Now := StepTime;
  while MicTapsPopTime(Tap) do
  begin
    if (Tap.Player < 0) or (Tap.Player >= IMaxPlayerCount) then
      Continue;
    TapTime := Now - (SDL_GetTicks - Tap.Ticks) - CAL_START_MS;
    Beat := Floor((TapTime + CAL_EARLY_MS) / CAL_BEAT_MS);
    if (Beat < 0) or (Beat >= CAL_BEATS) then
      Continue;
    // the microphone may also hear the click, or somebody else's tap: the
    // loudest one is its own
    if Tap.Peak > Peaks[Step, Tap.Player, Beat] then
    begin
      Peaks[Step, Tap.Player, Beat] := Tap.Peak;
      Delays[Step, Tap.Player, Beat] := TapTime - Beat * CAL_BEAT_MS;
    end;
  end;
end;

procedure Sort(var Values: array of single; Count: integer);
var
  I, J: integer;
  V: single;
begin
  for I := 1 to Count - 1 do
  begin
    V := Values[I];
    J := I - 1;
    while (J >= 0) and (Values[J] > V) do
    begin
      Values[J + 1] := Values[J];
      Dec(J);
    end;
    Values[J + 1] := V;
  end;
end;

function Median(var Values: array of single; Count: integer): single;
begin
  Sort(Values, Count);
  if Odd(Count) then
    Result := Values[Count div 2]
  else
    Result := (Values[Count div 2 - 1] + Values[Count div 2]) / 2;
end;

procedure TScreenOptionsCalibrate.Evaluate;
var
  S: TCalStep;
  P, Q, Beat, Count, Kept, Players: integer;
  Values: array[0..CAL_BEATS-1] of single;
  Middle, Low1, High1, Difference: single;
  Other: boolean;
begin
  for S := csSound to csPicture do
    for P := 0 to IMaxPlayerCount - 1 do
    begin
      Results[S, P].Valid := false;
      Count := 0;
      for Beat := CAL_LEAD_IN to CAL_BEATS - 1 do
      begin
        if Peaks[S, P, Beat] = 0 then
          Continue;
        // a tap on another microphone, heard by this one
        Other := false;
        for Q := 0 to IMaxPlayerCount - 1 do
          if (Peaks[S, Q, Beat] > 4 * Peaks[S, P, Beat]) and
             (Abs(Delays[S, Q, Beat] - Delays[S, P, Beat]) < 100) then
            Other := true;
        if Other then
          Continue;
        Values[Count] := Delays[S, P, Beat];
        Inc(Count);
      end;
      Results[S, P].Count := Count;
      if Count < MIN_TAPS then
        Continue;

      Middle := Median(Values, Count);
      Kept := 0;
      for Beat := 0 to Count - 1 do
        if Abs(Values[Beat] - Middle) <= OUTLIER_MS then
        begin
          Values[Kept] := Values[Beat];
          Inc(Kept);
        end;
      Results[S, P].Count := Kept;
      if Kept < MIN_TAPS then
        Continue;
      Middle := Median(Values, Kept);
      for Beat := 0 to Kept - 1 do
        Values[Beat] := Abs(Values[Beat] - Middle);
      Results[S, P].Delay := Round(Middle);
      Results[S, P].Spread := Round(Median(Values, Kept));
      Results[S, P].Valid := Results[S, P].Spread <= MAX_SPREAD_MS;
      Log.LogStatus(Format('Step %d, player %d: %d ms, spread %d ms, %d taps',
        [Ord(S) + 1, P + 1, Results[S, P].Delay, Results[S, P].Spread, Kept]), 'Calibrate');
    end;

  // one delay for all microphones: halfway between the first and the last
  HasNew := false;
  Low1 := 0;
  High1 := 0;
  Difference := 0;
  Players := 0;
  for P := 0 to IMaxPlayerCount - 1 do
    if Results[csSound, P].Valid then
    begin
      if (not HasNew) or (Results[csSound, P].Delay < Low1) then
        Low1 := Results[csSound, P].Delay;
      if (not HasNew) or (Results[csSound, P].Delay > High1) then
        High1 := Results[csSound, P].Delay;
      HasNew := true;
      if Results[csPicture, P].Valid then
      begin
        Values[Min(Players, High(Values))] := Results[csSound, P].Delay - Results[csPicture, P].Delay;
        Inc(Players);
      end;
    end;
  if not HasNew then
    Exit;

  if Players > 0 then
    Difference := Median(Values, Players);
  if Abs(Difference) < MIN_AV_MS then
    Difference := 0;
  Difference := RoundTo10(Difference);
  // both were measured with the audio/video delay of now; the song time the
  // notes are scored with moves with it
  NewAV := Ini.AVDelay + Round(Difference);
  NewMic := Max(0, RoundTo10((Low1 + High1) / 2 - Difference + ANALYSIS_MS));
end;

procedure TScreenOptionsCalibrate.UpdateTexts;

  function Describe(S: TCalStep; P: integer): UTF8String;
  begin
    if Results[S, P].Valid then
      Result := Format('%d ms (±%d)', [Results[S, P].Delay, Results[S, P].Spread])
    else if Results[S, P].Count = 0 then
      Result := '-'
    else
      Result := Language.Translate('SING_OPTIONS_CALIBRATE_UNCLEAR');
  end;

var
  P, Beat: integer;
begin
  if Running then
  begin
    Beat := EnsureRange(Floor((StepTime - CAL_START_MS) / CAL_BEAT_MS) + 1, 0, CAL_BEATS);
    if Step = csSound then
      Text[StatusText].Text := Format(Language.Translate('SING_OPTIONS_CALIBRATE_DO_SOUND'), [Beat, CAL_BEATS])
    else
      Text[StatusText].Text := Format(Language.Translate('SING_OPTIONS_CALIBRATE_DO_PICTURE'), [Beat, CAL_BEATS]);
  end
  else if Saved then
    Text[StatusText].Text := Language.Translate('SING_OPTIONS_CALIBRATE_SAVED')
  else if HasNew then
    Text[StatusText].Text := Language.Translate('SING_OPTIONS_CALIBRATE_DONE')
  else
    Text[StatusText].Text := Language.Translate('SING_OPTIONS_CALIBRATE_INTRO');

  for P := 0 to IMaxPlayerCount - 1 do
    if P >= IPlayersVals[Ini.Players] then
      Text[PlayerText[P]].Text := ''
    else
      Text[PlayerText[P]].Text := Format(Language.Translate('SING_OPTIONS_CALIBRATE_PLAYER'),
        [P + 1, Describe(csSound, P), Describe(csPicture, P)]);

  if HasNew then
    Text[NewText].Text := Format(Language.Translate('SING_OPTIONS_CALIBRATE_NEW'),
      [Ini.MicDelay, NewMic, Ini.AVDelay, NewAV])
  else
    Text[NewText].Text := Format(Language.Translate('SING_OPTIONS_CALIBRATE_NOW'), [Ini.MicDelay, Ini.AVDelay]);
end;

procedure TScreenOptionsCalibrate.Save;
begin
  if not HasNew then
  begin
    ScreenPopupError.ShowPopup(Language.Translate('SING_OPTIONS_CALIBRATE_NOTHING'));
    Exit;
  end;
  Log.LogStatus(Format('Microphone delay %d -> %d ms, audio/video delay %d -> %d ms',
    [Ini.MicDelay, NewMic, Ini.AVDelay, NewAV]), 'Calibrate');
  Ini.MicDelay := NewMic;
  Ini.AVDelay := NewAV;
  Ini.Save;
  // these results belong to the old delays
  HasNew := false;
  Saved := true;
  FillChar(Peaks, SizeOf(Peaks), 0);
  FillChar(Results, SizeOf(Results), 0);
  AudioPlayback.PlaySound(SoundLib.Start);
  UpdateTexts;
end;

function TScreenOptionsCalibrate.Draw: boolean;
begin
  if Running then
  begin
    ReadTaps;
    if StepTime > CAL_START_MS + CAL_BEATS * CAL_BEAT_MS - CAL_EARLY_MS then
    begin
      StopStep;
      Evaluate;
      AudioPlayback.PlaySound(SoundLib.Start);
    end;
    UpdateTexts;
  end;
  Result := inherited Draw;
end;

function TScreenOptionsCalibrate.DrawFG: boolean;
const
  LANE_H = 20;
var
  P, Beat: integer;
  X, Y, W, Phase, Near: single;
  Col: TRGB;
begin
  Result := inherited DrawFG;
  X := PanelX;
  W := PanelW;
  Y := PanelY + 29;

  // the color of each player, brighter while it taps, and its taps so far
  for P := 0 to IPlayersVals[Ini.Players] - 1 do
  begin
    Col := GetPlayerColor(Ini.PlayerColor[P]);
    Near := 0.55;
    if Running and (MicTapLastTicks(P) <> 0) and (SDL_GetTicks - MicTapLastTicks(P) < 150) then
      Near := 1;
    Renderer.DrawQuad(X, Text[PlayerText[P]].Y + 3, 0, 16, 16, Col.R, Col.G, Col.B, Near);
    if Running then
    begin
      for Beat := 0 to CAL_BEATS - 1 do
        if Peaks[Step, P, Beat] > 0 then
          Renderer.DrawQuad(X + W - (CAL_BEATS - Beat) * 9, Text[PlayerText[P]].Y + 5, 0, 6, 12, Col.R, Col.G, Col.B, 1);
    end;
  end;

  if not (Running and (Step = csPicture)) then
    Exit;

  // a mark runs along the lane and crosses the line at the beat, like the
  // notes of a song; the line lights up at that moment
  Phase := (StepTime - CAL_START_MS) / CAL_BEAT_MS;
  if (Phase < -1) or (Phase > CAL_BEATS) then
    Exit;
  Phase := Phase - Floor(Phase + 0.5);  // -0.5 .. 0.5, 0 is the beat
  Renderer.DrawQuad(X, Y, 0, W, LANE_H, 1, 1, 1, 0.15);
  Near := Max(0, 1 - Max(0, Phase) * CAL_BEAT_MS / 150);
  if Phase < 0 then
    Near := 0;
  Renderer.DrawQuad(X + W / 2 - 2 - 8 * Near, Y - 3, 0, 4 + 16 * Near, LANE_H + 6, 1, 0.8, 0.2, 0.6 + 0.4 * Near);
  Renderer.DrawQuad(X + W / 2 + Phase * W - 5, Y + 3, 0, 10, LANE_H - 6, 1, 1, 1, 1);
end;

end.
