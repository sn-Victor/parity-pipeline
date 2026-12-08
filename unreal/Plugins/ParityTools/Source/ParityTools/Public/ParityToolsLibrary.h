// The plugin's functions for Blueprints and Python (unreal.ParityToolsLibrary).
#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "ParityToolsLibrary.generated.h"

UCLASS()
class PARITYTOOLS_API UParityToolsLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/** Runs the Parity validator on a shot; returns the report as JSON (issues by rule, severity, prim). */
	UFUNCTION(BlueprintCallable, Category = "Parity")
	static FString ValidateShot(const FString& UsdPath);

	/** Compares the current level with what the shot says Unreal should get; returns the report as JSON. */
	UFUNCTION(BlueprintCallable, Category = "Parity")
	static FString CheckLevel(const FString& UsdPath);

	/** Opens Tools > Parity > Shot Validation on the shot. */
	UFUNCTION(BlueprintCallable, Category = "Parity")
	static bool OpenValidationPanel(const FString& UsdPath);

	/**
	 * Draws the Shot Validation panel off-screen, after validating the shot (or checking the
	 * level with bLevelCheck), and writes it to a PNG. Works without a visible editor window.
	 */
	UFUNCTION(BlueprintCallable, Category = "Parity")
	static bool RenderValidationPanel(const FString& UsdPath, const FString& PngPath, bool bLevelCheck = false,
	                                  int32 Width = 1200, int32 Height = 560);
};
