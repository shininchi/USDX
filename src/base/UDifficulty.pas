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

unit UDifficulty;

{*
 * How hard a song is to sing, in one to three stars.
 *
 * The notes of each song are measured when the songs are loaded: how much
 * of the singing is high or very high, how long the notes are held, how
 * little rest there is and the range. High notes weigh the most. It is the
 * effort of the voice, not the points a player would get.
 *
 * Many songs are written an octave away from the voice, as the octave does
 * not count for the score. It is right when the pitch of the voice was
 * measured (a .pitch file next to the song); else it is guessed from the
 * usual range of singers and from the other songs of the artist.
 *
 * For the songs of resources/stars.txt the voice itself was measured, with
 * the high notes counted by the kind of voice: women and children sing higher
 * without more effort. Those stars win over the ones worked out here.
 *
 * The stars set by hand are kept in the score database and win over all.
 *}

interface

{$IFDEF FPC}
  {$MODE Delphi}
{$ENDIF}

{$I switches.inc}

uses
  Classes,
  USong;

const
  MAX_STARS = 3;

// measures the notes of a song, from its file; the stars come with RateSongs
procedure MeasureSong(Song: TSong);
// gives the songs of the list (TSong) their stars
procedure RateSongs(List: TList);
// stars set by hand, 0 = the measured ones again
procedure SetSongStars(const Artist, Title: UTF8String; Stars: integer);
// Stars of MAX_STARS lit, from Left to the right, each one Size wide
procedure DrawStars(Left, Top, Size: single; Stars: integer; Alpha: single = 1);

implementation

uses
  Math,
  SysUtils,
  UDataBase,
  ULog,
  UPath,
  UPathUtils,
  URenderer,
  USongRequests,
  USongs;

const
  MIN_NOTES = 40;
  // D#4 and F4, as tone 0 is C3
  HIGH_TONE      = 15;
  VERY_HIGH_TONE = 17;
  // from the 1210 songs it was made with: 40% one star, 35% two, 25% three
  TWO_STARS   = 1.567;
  THREE_STARS = 4.651;
  MAX_TONE = 128; // tones -MAX_TONE..MAX_TONE

function Share(Value, Full: real): real;
begin
  Result := EnsureRange(Value / Full, 0, 1);
end;

// how many semitones, in octaves, bring this tone to where people sing
function OctaveShift(Tone: real): integer;
begin
  Result := 12 * Round((9 - Tone) / 12);
end;

// the next part of a line up to a space; false at its end
function NextNumber(const Line: AnsiString; var Pos: integer; out Value: integer): boolean;
var
  Start: integer;
begin
  while (Pos <= Length(Line)) and (Line[Pos] = ' ') do
    Inc(Pos);
  Start := Pos;
  while (Pos <= Length(Line)) and (Line[Pos] <> ' ') do
    Inc(Pos);
  Result := TryStrToInt(Copy(Line, Start, Pos - Start), Value);
end;

procedure MeasureSong(Song: TSong);
type
  THeld = record
    Len:  real;
    Tone: integer; // the highest one
  end;
var
  FileName: IPath;
  SongFile: TTextFileStream;
  Line:     AnsiString;
  Goes:     boolean;
  Pos, Beat, Len, Tone: integer;
  Count, HeldCount, I, S: integer;
  BeatSec, Start, Dur, FirstStart, LastStart, LastEnd: real;
  Tones:    array[-MAX_TONE..MAX_TONE] of real; // seconds sung on each tone
  Held:     array of THeld;               // syllables, with their ~ notes
  Total, HeldTotal, LongTime, Sum, HighTime, VeryHighTime, HighHeld: real;
  VeryLong: integer;

  // the tone below which this part of the singing is
  function ToneAt(Part: real): integer;
  var
    T: integer;
  begin
    Sum := 0;
    for T := -MAX_TONE to MAX_TONE do
    begin
      Sum := Sum + Tones[T];
      if (Tones[T] > 0) and (Sum >= Part * Total) then
        Exit(T);
    end;
    Result := MAX_TONE;
  end;

begin
  Song.Effort := Default(TSongEffort);
  if Song.Relative or (Song.BPM <= 0) then
    Exit;
  FileName := Song.Path.Append(Song.FileName);
  Count := 0;
  HeldCount := 0;
  FirstStart := 0;
  LastStart := 0;
  LastEnd := 0;
  Total := 0;
  for I := -MAX_TONE to MAX_TONE do
    Tones[I] := 0;
  Held := nil;
  // Song.BPM is four times the one of the file
  BeatSec := 60 / Song.BPM;

  try
    SongFile := TMemTextFileStream.Create(FileName, fmOpenRead);
  except
    Exit;
  end;
  try
    while SongFile.ReadLine(Line) do
    begin
      if Line <> '' then
        case Line[1] of
          // only the first voice of a duet
          'P': if Count > 0 then
                 Break;
          ':', '*':
            begin
              Pos := 2;
              if NextNumber(Line, Pos, Beat) and NextNumber(Line, Pos, Len) and NextNumber(Line, Pos, Tone) then
              begin
                Start := Beat * BeatSec;
                Dur := Len * BeatSec;
                Tone := EnsureRange(Tone, -MAX_TONE, MAX_TONE);
                while (Pos <= Length(Line)) and (Line[Pos] = ' ') do
                  Inc(Pos);
                // the same syllable goes on
                Goes := (HeldCount > 0) and (Pos <= Length(Line)) and (Line[Pos] = '~') and
                        (Start - LastEnd < 0.15);
                if not Goes then
                begin
                  if HeldCount > High(Held) then
                    SetLength(Held, HeldCount * 2 + 256);
                  Held[HeldCount].Len := 0;
                  Held[HeldCount].Tone := Tone;
                  Inc(HeldCount);
                end;
                // from its first note to the end of the last one
                if Goes then
                  Held[HeldCount - 1].Len := Held[HeldCount - 1].Len + (Start - LastEnd) + Dur
                else
                  Held[HeldCount - 1].Len := Dur;
                Held[HeldCount - 1].Tone := Max(Held[HeldCount - 1].Tone, Tone);
                Tones[Tone] := Tones[Tone] + Dur;
                Total := Total + Dur;
                if Count = 0 then
                  FirstStart := Start;
                LastStart := Start;
                LastEnd := Start + Dur;
                Inc(Count);
              end;
            end;
        end;
    end;
  finally
    SongFile.Free;
  end;

  if (Count < MIN_NOTES) or (Total <= 0) or (LastStart <= FirstStart) then
    Exit;

  HeldTotal := 0;
  LongTime := 0;
  VeryLong := 0;
  for I := 0 to HeldCount - 1 do
  begin
    HeldTotal := HeldTotal + Held[I].Len;
    if Held[I].Len >= 1 then
      LongTime := LongTime + Held[I].Len;
    if Held[I].Len >= 1.5 then
      Inc(VeryLong);
  end;

  with Song.Effort do
  begin
    Known := true;
    Exact := FileName.SetExtension(RawByteString('.pitch')).IsFile;
    Median := ToneAt(0.5);
    if Exact then
      Shift := 0
    else
      Shift := OctaveShift(Median);
    Rest := Share(LongTime / HeldTotal, 0.4) +
      0.5 * Share(VeryLong / ((LastStart - FirstStart) / 60), 4) +
      0.5 * Share(Total / (LastEnd - FirstStart), 0.7) +
      0.5 * Share(ToneAt(0.95) - ToneAt(0.05), 17);
    // the high notes, as written or an octave away from the guess
    for S := -1 to 1 do
    begin
      HighTime := 0;
      VeryHighTime := 0;
      for I := -MAX_TONE to MAX_TONE do
      begin
        if I + Shift + 12 * S >= HIGH_TONE then
          HighTime := HighTime + Tones[I];
        if I + Shift + 12 * S >= VERY_HIGH_TONE then
          VeryHighTime := VeryHighTime + Tones[I];
      end;
      HighHeld := 0;
      for I := 0 to HeldCount - 1 do
        if (Held[I].Len >= 0.6) and (Held[I].Tone + Shift + 12 * S >= HIGH_TONE) then
          HighHeld := HighHeld + Held[I].Len;
      HighNotes[S] := 3 * Share(HighTime / Total, 0.4) + 2 * Share(VeryHighTime / Total, 0.2) +
        1.5 * Share(HighHeld / HeldTotal, 0.2);
    end;
  end;
end;

// "The Beatles" and "the beatles!" are the same artist
function ArtistKey(Song: TSong): UTF8String;
var
  I: integer;
begin
  Result := '';
  for I := 1 to Length(Song.ArtistASCII) do
    if Song.ArtistASCII[I] in ['a'..'z', '0'..'9'] then
      Result := Result + Song.ArtistASCII[I];
end;

// artist, tab and title -> stars, of the songs whose voice was measured
procedure ReadMeasuredStars(List: TStringList);
var
  FileName: IPath;
  StarsFile: TTextFileStream;
  Line: AnsiString;
  Stars: integer;
begin
  FileName := ResourcesPath.Append('stars.txt');
  if not FileName.IsFile then
    Exit;
  try
    StarsFile := TMemTextFileStream.Create(FileName, fmOpenRead);
    try
      while StarsFile.ReadLine(Line) do
      begin
        Line := TrimRight(Line);
        if (Length(Line) < 5) or (Line[1] = '#') or (Line[Length(Line) - 1] <> #9) then
          Continue;
        Stars := Ord(Line[Length(Line)]) - Ord('0');
        if Stars in [1..MAX_STARS] then
          List.AddObject(Copy(Line, 1, Length(Line) - 2), TObject(PtrInt(Stars)));
      end;
    finally
      StarsFile.Free;
    end;
  except
    on E: Exception do
      Log.LogError(E.Message, 'ReadMeasuredStars');
  end;
end;

function CompareTones(A, B: Pointer): integer;
begin
  Result := PtrInt(A) - PtrInt(B);
end;

procedure RateSongs(List: TList);
var
  Artists: TStringList; // key -> TList with the usual tone of each song
  ByHand:  TStringList; // artist and title -> stars
  Measured: TStringList; // the same
  Song:    TSong;
  Tones:   TList;
  I, S, Best, Index: integer;
  Usual, Effort: real;
begin
  Artists := TStringList.Create;
  ByHand := TStringList.Create;
  Measured := TStringList.Create;
  try
    Artists.Sorted := true;
    ByHand.CaseSensitive := true;
    ByHand.Sorted := true;
    if DataBase <> nil then
      DataBase.ReadSongStars(ByHand);
    Measured.CaseSensitive := true;
    Measured.Sorted := true;
    ReadMeasuredStars(Measured);

    for I := 0 to List.Count - 1 do
    begin
      Song := TSong(List[I]);
      if not Song.Effort.Known then
        Continue;
      S := Song.Effort.Median + Song.Effort.Shift;
      // both octaves are possible: it tells nothing of the others
      if not Song.Effort.Exact and ((S < 5) or (S > 13)) then
        Continue;
      if not Artists.Find(ArtistKey(Song), Index) then
        Index := Artists.AddObject(ArtistKey(Song), TList.Create);
      TList(Artists.Objects[Index]).Add(Pointer(PtrInt(S)));
    end;
    for I := 0 to Artists.Count - 1 do
      TList(Artists.Objects[I]).Sort(CompareTones);

    for I := 0 to List.Count - 1 do
    begin
      Song := TSong(List[I]);
      Song.Stars := 0;
      if Song.Effort.Known then
      begin
        Best := 0;
        if not Song.Effort.Exact and Artists.Find(ArtistKey(Song), Index) then
        begin
          Tones := TList(Artists.Objects[Index]);
          if Tones.Count >= 3 then
          begin
            Usual := (PtrInt(Tones[(Tones.Count - 1) div 2]) + PtrInt(Tones[Tones.Count div 2])) / 2;
            Best := -1;
            for S := 0 to 1 do
              if Abs(Song.Effort.Median + Song.Effort.Shift + 12 * S - Usual) <
                 Abs(Song.Effort.Median + Song.Effort.Shift + 12 * Best - Usual) then
                Best := S;
          end;
        end;
        Effort := Song.Effort.HighNotes[Best] + Song.Effort.Rest;
        Song.Stars := 1 + Ord(Effort > TWO_STARS) + Ord(Effort > THREE_STARS);
      end;
      if Measured.Find(Song.Artist + #9 + Song.Title, Index) then
        Song.Stars := PtrInt(Measured.Objects[Index]);
      Song.StarsByHand := ByHand.Find(Song.Artist + #9 + Song.Title, Index);
      if Song.StarsByHand then
        Song.Stars := PtrInt(ByHand.Objects[Index]);
    end;
  finally
    for I := 0 to Artists.Count - 1 do
      Artists.Objects[I].Free;
    Artists.Free;
    ByHand.Free;
    Measured.Free;
  end;
  if SongRequests <> nil then
    SongRequests.RefreshStars;
end;

procedure SetSongStars(const Artist, Title: UTF8String; Stars: integer);
begin
  if (DataBase = nil) or (Songs = nil) then
    Exit;
  DataBase.WriteSongStars(Artist, Title, EnsureRange(Stars, 0, MAX_STARS));
  Log.LogStatus(Format('Stars of "%s - %s" set to %d', [Artist, Title, Stars]), 'Difficulty');
  RateSongs(Songs.SongList);
end;

procedure DrawStar(CX, CY, R, ColR, ColG, ColB, Alpha: single);
const
  INNER = 0.45;
var
  I: integer;
  X, Y: array[0..10] of single;
  Radius: single;
begin
  for I := 0 to 10 do
  begin
    if Odd(I) then
      Radius := R * INNER
    else
      Radius := R;
    X[I] := CX + Radius * Sin(I * Pi / 5);
    Y[I] := CY - Radius * Cos(I * Pi / 5);
  end;
  for I := 0 to 9 do
    Renderer.DrawTriangle(CX, CY, X[I], Y[I], X[I + 1], Y[I + 1], 0, ColR, ColG, ColB, Alpha);
end;

procedure DrawStars(Left, Top, Size: single; Stars: integer; Alpha: single);
var
  I: integer;
  CX, CY: single;
  DepthTest: boolean;
begin
  if Stars <= 0 then
    Exit;
  DepthTest := Renderer.DepthTest;
  Renderer.DepthTest := false;
  CY := Top + Size / 2;
  for I := 0 to MAX_STARS - 1 do
  begin
    CX := Left + Size * (I + 0.5);
    DrawStar(CX, CY, Size * 0.62, 0.1, 0.07, 0.02, 0.85 * Alpha);
    if I < Stars then
      DrawStar(CX, CY, Size * 0.46, 1, 0.8, 0.22, Alpha)
    else
      DrawStar(CX, CY, Size * 0.46, 0.45, 0.45, 0.5, 0.8 * Alpha);
  end;
  Renderer.DepthTest := DepthTest;
end;

end.
