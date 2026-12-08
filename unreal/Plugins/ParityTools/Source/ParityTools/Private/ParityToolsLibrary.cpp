#include "ParityToolsLibrary.h"

#include "Engine/TextureRenderTarget2D.h"
#include "ImageUtils.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "ParityToolsModule.h"
#include "ParityValidation.h"
#include "RenderingThread.h"
#include "SParityValidationPanel.h"
#include "Serialization/BufferArchive.h"
#include "Slate/WidgetRenderer.h"
#include "Widgets/Layout/SBox.h"

FString UParityToolsLibrary::ValidateShot(const FString& UsdPath)
{
	FString Json;
	const FParityReport Report = ParityValidation::Validate(UsdPath, &Json);
	return Report.Error.IsEmpty() ? Json : FString::Printf(TEXT("{\"error\": \"%s\"}"),
	                                                        *Report.Error.ReplaceCharWithEscapedChar());
}

FString UParityToolsLibrary::CheckLevel(const FString& UsdPath)
{
	FString Json;
	const FParityReport Report = ParityValidation::LevelCheck(UsdPath, &Json);
	return Report.Error.IsEmpty() ? Json : FString::Printf(TEXT("{\"error\": \"%s\"}"),
	                                                        *Report.Error.ReplaceCharWithEscapedChar());
}

bool UParityToolsLibrary::OpenValidationPanel(const FString& UsdPath)
{
	return FParityToolsModule::OpenValidationPanel(UsdPath);
}

bool UParityToolsLibrary::RenderValidationPanel(const FString& UsdPath, const FString& PngPath, bool bLevelCheck,
                                                int32 Width, int32 Height)
{
	TSharedRef<SParityValidationPanel> Panel = SNew(SParityValidationPanel).UsdPath(UsdPath);
	if (bLevelCheck)
	{
		Panel->RunLevelCheck();
	}
	else
	{
		Panel->RunValidate();
	}
	const FVector2D Size(Width, Height);
	TSharedRef<SWidget> Root = SNew(SBox).WidthOverride(Width).HeightOverride(Height)[Panel];
	FWidgetRenderer Renderer(true, true);
	UTextureRenderTarget2D* Target = FWidgetRenderer::CreateTargetFor(Size, TF_Bilinear, true);
	if (Target == nullptr)
	{
		return false;
	}
	Target->AddToRoot();
	// the first passes lay out the list and fill the font cache; the last one is the image
	for (int32 Pass = 0; Pass < 3; ++Pass)
	{
		Renderer.DrawWidget(Target, Root, Size, 1.0f / 30.0f, false);
		FlushRenderingCommands();
	}
	FBufferArchive Png;
	const bool bEncoded = FImageUtils::ExportRenderTarget2DAsPNG(Target, Png);
	Target->RemoveFromRoot();
	return bEncoded && FFileHelper::SaveArrayToFile(Png, *PngPath);
}
