using UnrealBuildTool;

public class ParityTools : ModuleRules
{
	public ParityTools(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
		PublicDependencyModuleNames.AddRange(new string[] { "Core", "CoreUObject", "Engine" });
		PrivateDependencyModuleNames.AddRange(new string[]
		{
			"Slate", "SlateCore", "InputCore", "UnrealEd", "ToolMenus", "Json", "PythonScriptPlugin",
			"UMG", "RenderCore", "DesktopPlatform", "Projects"
		});
	}
}
