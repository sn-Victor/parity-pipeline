#include "ParityToolsModule.h"

#include "Framework/Docking/TabManager.h"
#include "SParityValidationPanel.h"
#include "ToolMenus.h"
#include "Widgets/Docking/SDockTab.h"

#define LOCTEXT_NAMESPACE "ParityTools"

const FName FParityToolsModule::ValidationTabName("ParityShotValidation");

namespace
{
	TWeakPtr<SParityValidationPanel> OpenPanel;
}

void FParityToolsModule::StartupModule()
{
	FGlobalTabmanager::Get()->RegisterNomadTabSpawner(
		ValidationTabName, FOnSpawnTab::CreateRaw(this, &FParityToolsModule::SpawnValidationTab))
		.SetDisplayName(LOCTEXT("TabTitle", "Parity Shot Validation"))
		.SetTooltipText(LOCTEXT("TabTip", "Validate a shot and check the level against it"))
		.SetMenuType(ETabSpawnerMenuType::Hidden);
	UToolMenus::RegisterStartupCallback(FSimpleMulticastDelegate::FDelegate::CreateRaw(this, &FParityToolsModule::RegisterMenus));
}

void FParityToolsModule::ShutdownModule()
{
	if (UObjectInitialized())
	{
		UToolMenus::UnRegisterStartupCallback(this);
		UToolMenus::UnregisterOwner(this);
	}
	if (FSlateApplication::IsInitialized())
	{
		FGlobalTabmanager::Get()->UnregisterNomadTabSpawner(ValidationTabName);
	}
}

void FParityToolsModule::RegisterMenus()
{
	FToolMenuOwnerScoped Owner(this);
	UToolMenu* Menu = UToolMenus::Get()->ExtendMenu("LevelEditor.MainMenu.Tools");
	FToolMenuSection& Section = Menu->FindOrAddSection("Parity", LOCTEXT("ParitySection", "Parity"));
	Section.AddMenuEntry(
		"ParityShotValidation",
		LOCTEXT("MenuEntry", "Shot Validation"),
		LOCTEXT("MenuTip", "Validate a Parity shot and check the level against it"),
		FSlateIcon(),
		FUIAction(FExecuteAction::CreateLambda([]() { FGlobalTabmanager::Get()->TryInvokeTab(ValidationTabName); })));
}

TSharedRef<SDockTab> FParityToolsModule::SpawnValidationTab(const FSpawnTabArgs&)
{
	TSharedRef<SParityValidationPanel> Panel = SNew(SParityValidationPanel);
	OpenPanel = Panel;
	return SNew(SDockTab).TabRole(ETabRole::NomadTab)[Panel];
}

bool FParityToolsModule::OpenValidationPanel(const FString& UsdPath)
{
	TSharedPtr<SDockTab> Tab = FGlobalTabmanager::Get()->TryInvokeTab(ValidationTabName);
	TSharedPtr<SParityValidationPanel> Panel = OpenPanel.Pin();
	if (!Tab.IsValid() || !Panel.IsValid())
	{
		return false;
	}
	if (!UsdPath.IsEmpty())
	{
		Panel->SetUsdPath(UsdPath);
		Panel->RunValidate();
	}
	return true;
}

#undef LOCTEXT_NAMESPACE

IMPLEMENT_MODULE(FParityToolsModule, ParityTools)
