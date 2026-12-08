#include "ParityValidation.h"

#include "Dom/JsonObject.h"
#include "Editor.h"
#include "EngineUtils.h"
#include "GameFramework/Actor.h"
#include "HAL/FileManager.h"
#include "IPythonScriptPlugin.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"

int32 FParityReport::Count(const FString& Severity) const
{
	int32 N = 0;
	for (const TSharedPtr<FParityIssue>& Issue : Issues)
	{
		N += Issue->Severity == Severity ? 1 : 0;
	}
	return N;
}

namespace ParityValidation
{
	static FString PythonString(const FString& Value)
	{
		// a raw triple-quoted literal: Windows paths keep their backslashes
		return FString::Printf(TEXT("r'''%s'''"), *Value.Replace(TEXT("'''"), TEXT("")));
	}

	bool ParseReport(const FString& Json, FParityReport& Out)
	{
		TSharedPtr<FJsonObject> Root;
		const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Json);
		if (!FJsonSerializer::Deserialize(Reader, Root) || !Root.IsValid())
		{
			Out.Error = TEXT("the report isn't JSON");
			return false;
		}
		Root->TryGetStringField(TEXT("usd"), Out.UsdPath);
		Root->TryGetStringField(TEXT("summary"), Out.Summary);
		Root->TryGetStringField(TEXT("error"), Out.Error);
		Root->TryGetBoolField(TEXT("ok"), Out.bOk);
		const TArray<TSharedPtr<FJsonValue>>* Items = nullptr;
		if (Root->TryGetArrayField(TEXT("issues"), Items))
		{
			for (const TSharedPtr<FJsonValue>& Item : *Items)
			{
				const TSharedPtr<FJsonObject> Obj = Item->AsObject();
				if (!Obj.IsValid())
				{
					continue;
				}
				TSharedPtr<FParityIssue> Issue = MakeShared<FParityIssue>();
				Obj->TryGetStringField(TEXT("severity"), Issue->Severity);
				Obj->TryGetStringField(TEXT("rule"), Issue->Rule);
				Obj->TryGetStringField(TEXT("path"), Issue->Path);
				Obj->TryGetStringField(TEXT("message"), Issue->Message);
				Obj->TryGetBoolField(TEXT("fixable"), Issue->bFixable);
				Out.Issues.Add(Issue);
			}
		}
		// errors first, then warnings, then the rest; by rule within each
		auto Rank = [](const FString& S) { return S == TEXT("error") ? 0 : S == TEXT("warning") ? 1 : 2; };
		Out.Issues.StableSort([&Rank](const TSharedPtr<FParityIssue>& A, const TSharedPtr<FParityIssue>& B)
		{
			const int32 RA = Rank(A->Severity), RB = Rank(B->Severity);
			return RA != RB ? RA < RB : A->Rule < B->Rule;
		});
		return true;
	}

	FParityReport Run(const FString& Function, const FString& UsdPath, FString* OutJson)
	{
		FParityReport Report;
		Report.UsdPath = UsdPath;
		IPythonScriptPlugin* Python = IPythonScriptPlugin::Get();
		if (Python == nullptr || !Python->IsPythonAvailable())
		{
			Report.Error = TEXT("Python isn't available: enable the Python Editor Script Plugin");
			return Report;
		}
		const FString JsonPath = FPaths::ConvertRelativePathToFull(
			FPaths::CreateTempFilename(*FPaths::ProjectSavedDir(), TEXT("ParityPanel_"), TEXT(".json")));
		FPythonCommandEx Command;
		Command.ExecutionMode = EPythonCommandExecutionMode::ExecuteFile;
		Command.FileExecutionScope = EPythonFileExecutionScope::Private;
		Command.Command = FString::Printf(
			TEXT("import parity_unreal.panel as panel\npanel.%s(%s, %s)\n"),
			*Function, *PythonString(UsdPath), *PythonString(JsonPath));
		if (!Python->ExecPythonCommandEx(Command))
		{
			Report.Error = Command.CommandResult.IsEmpty() ? TEXT("the Python side failed") : Command.CommandResult;
			return Report;
		}
		FString Json;
		if (!FFileHelper::LoadFileToString(Json, *JsonPath))
		{
			Report.Error = FString::Printf(TEXT("no report at %s"), *JsonPath);
			return Report;
		}
		IFileManager::Get().Delete(*JsonPath);
		if (OutJson)
		{
			*OutJson = Json;
		}
		ParseReport(Json, Report);
		return Report;
	}

	FParityReport Validate(const FString& UsdPath, FString* OutJson)
	{
		return Run(TEXT("validate_to_file"), UsdPath, OutJson);
	}

	FParityReport LevelCheck(const FString& UsdPath, FString* OutJson)
	{
		return Run(TEXT("level_check_to_file"), UsdPath, OutJson);
	}

	bool SelectActorForPrim(const FString& PrimPath)
	{
		if (GEditor == nullptr)
		{
			return false;
		}
		UWorld* World = GEditor->GetEditorWorldContext().World();
		if (World == nullptr)
		{
			return false;
		}
		TArray<FString> Names;
		PrimPath.ParseIntoArray(Names, TEXT("/"), true);
		// the prim itself first, then its ancestors: a child prim is a component of an actor above it
		for (int32 i = Names.Num() - 1; i >= 0; --i)
		{
			for (TActorIterator<AActor> It(World); It; ++It)
			{
				if (It->GetActorLabel() == Names[i])
				{
					GEditor->SelectNone(false, true);
					GEditor->SelectActor(*It, true, true);
					GEditor->MoveViewportCamerasToActor(**It, false);
					return true;
				}
			}
		}
		return false;
	}
}
