// The validator's report as the panel shows it, and the bridge to Parity's Python.
#pragma once

#include "CoreMinimal.h"

/** One row of the panel: a validation issue, or a level-check difference. */
struct PARITYTOOLS_API FParityIssue
{
	FString Severity;   // "error", "warning", "info"
	FString Rule;       // "M002", "X004", ... or "LEVEL"
	FString Path;       // the prim
	FString Message;
	bool bFixable = false;
};

struct PARITYTOOLS_API FParityReport
{
	FString UsdPath;
	FString Summary;
	FString Error;      // set when the run itself failed
	bool bOk = false;
	TArray<TSharedPtr<FParityIssue>> Issues;

	int32 Count(const FString& Severity) const;
};

namespace ParityValidation
{
	/** Runs parity_unreal.panel.<Function>(usd_path, json) in the Python plugin and reads the JSON. */
	PARITYTOOLS_API FParityReport Run(const FString& Function, const FString& UsdPath, FString* OutJson = nullptr);

	/** The validator on the shot (parity.validate, the rules every Parity tool runs). */
	PARITYTOOLS_API FParityReport Validate(const FString& UsdPath, FString* OutJson = nullptr);

	/** The current level against the shot's manifest (parity_unreal.verify). */
	PARITYTOOLS_API FParityReport LevelCheck(const FString& UsdPath, FString* OutJson = nullptr);

	/** Parses the JSON the Python side writes. */
	PARITYTOOLS_API bool ParseReport(const FString& Json, FParityReport& Out);

	/** Selects the level actor a prim became: the deepest actor labelled with a name on its path. */
	PARITYTOOLS_API bool SelectActorForPrim(const FString& PrimPath);
}
