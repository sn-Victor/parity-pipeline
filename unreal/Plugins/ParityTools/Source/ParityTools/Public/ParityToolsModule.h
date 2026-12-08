// Parity Tools: the Unreal editor side of the Parity pipeline written in C++.
#pragma once

#include "CoreMinimal.h"
#include "Modules/ModuleInterface.h"

class SDockTab;
class FSpawnTabArgs;

class FParityToolsModule : public IModuleInterface
{
public:
	static const FName ValidationTabName;

	virtual void StartupModule() override;
	virtual void ShutdownModule() override;

	/** Brings up the Shot Validation panel, on usd_path if it isn't empty. */
	static bool OpenValidationPanel(const FString& UsdPath);

private:
	void RegisterMenus();
	TSharedRef<SDockTab> SpawnValidationTab(const FSpawnTabArgs& Args);
};
