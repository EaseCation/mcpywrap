"""ModSDK 3.10 module names, mcguide 36/07 Python whitelist snapshot (2026-10-28)."""

ALLOWED = frozenset("""
Preset Preset.Controller Preset.Controller.PresetApi Preset.Model Preset.Model.Block
Preset.Model.Block.BlockPreset Preset.Model.Blueprint Preset.Model.Blueprint.BaseUIBlueprintPart
Preset.Model.Blueprint.BaseUIBlueprintScreen Preset.Model.BoxData Preset.Model.Effect
Preset.Model.Effect.EffectObject Preset.Model.Effect.EffectPreset Preset.Model.Entity
Preset.Model.Entity.EntityObject Preset.Model.Entity.EntityPreset Preset.Model.GameObject
Preset.Model.PartBase Preset.Model.Player Preset.Model.Player.PlayerObject
Preset.Model.Player.PlayerPreset Preset.Model.PresetBase Preset.Model.SdkInterface
Preset.Model.Textboard Preset.Model.Textboard.TextboardObject Preset.Model.Textboard.TextboardPreset
Preset.Model.Transform Preset.Model.TransformObject Preset.Model.UI Preset.Model.UI.UIPreset
Preset.Parts Preset.Parts.CameraTrackPart Preset.Parts.EntityBasePart Preset.Parts.NavPointsPart
Preset.Parts.PlayerBasicPart Preset.Parts.PortalPart Preset.Parts.PostprocessPart
Preset.Parts.TriggerPart Preset.Parts.WorldPart Queue __future__ _md5 _random abc ast base64 binascii
bisect builtin_modules._inspect builtin_modules._operator cStringIO calendar client client.clientEvent
client.component client.component.achievementCompClient client.component.actionCompClient
client.component.actorMotionCompClient client.component.actorRenderCompClient
client.component.attrCompClient client.component.audioCustomCompClient
client.component.auxValueCompClient client.component.biomeCompClient client.component.blockCompClient
client.component.blockGeometryCompClient client.component.blockInfoCompClient
client.component.blockUseEventWhiteListCompClient client.component.brightnessCompClient
client.component.cameraCompClient client.component.chunkSourceCompClient
client.component.collisionBoxCompClient client.component.configCompClient
client.component.deviceCompClient client.component.effectCompClient
client.component.engineCompFactoryClient client.component.engineEffectBindControlComp
client.component.engineTypeCompClient client.component.fogCompClient
client.component.frameAniControlComp client.component.frameAniEntityBindComp
client.component.frameAniSkeletonBindComp client.component.frameAniTransComp
client.component.gameCompClient client.component.healthCompClient client.component.itemCompClient
client.component.modAttrCompClient client.component.modelCompClient client.component.nameCompClient
client.component.neteaseShopCompClient client.component.operationCompClient
client.component.particleControlComp client.component.particleEntityBindComp
client.component.particleSkeletonBindComp client.component.particleSystemCompClient
client.component.particleTransComp client.component.playerAnimCompClient
client.component.playerCompClient client.component.playerViewCompClient client.component.posCompClient
client.component.postProcessControlComp client.component.queryVariableCompClient
client.component.recipeCompClient client.component.rideCompClient client.component.rotCompClient
client.component.skyRenderCompClient client.component.tameCompClient
client.component.textBoardCompClient client.component.textNotifyCompClient
client.component.timeCompClient client.component.virtualWorldCompClient client.extraClientApi
client.system client.system.clientSystem client.ui client.ui.NativeScreenManager client.ui.controls
client.ui.controls.baseUIControl client.ui.controls.buttonUIControl client.ui.controls.gridUIControl
client.ui.controls.imageUIControl client.ui.controls.inputPanelUIControl
client.ui.controls.itemRendererUIControl client.ui.controls.labelUIControl
client.ui.controls.minimapUIControl client.ui.controls.neteaseComboBoxUIControl
client.ui.controls.neteasePaperDollUIControl client.ui.controls.progressBarUIControl
client.ui.controls.scrollViewUIControl client.ui.controls.selectionWheelUIControl
client.ui.controls.sliderUIControl client.ui.controls.stackPanelUIControl
client.ui.controls.switchToggleUIControl client.ui.controls.textEditBoxUIControl
client.ui.screenController client.ui.screenNode client.ui.viewBinder client.ui.viewRequest collections
common common.BiomeType common.BlockType common.EffectType common.EnchantType common.EntityType
common.ItemType common.KeyBoardType common.SysSoundType common.component
common.component.baseComponent common.component.blockPaletteComp common.entity
common.entity.entityconst common.minecraftEnum common.mod common.system common.system.baseSystem
common.utils common.utils.colorUtil common.utils.mcmath common.utils.timer contextlib copy datetime
fnmatch functools gzip hashlib heapq io itertools json keyword logging math mod
mod.builtin_modules._inspect mod.builtin_modules._operator mod.client mod.client.clientEvent
mod.client.component mod.client.component.achievementCompClient mod.client.component.actionCompClient
mod.client.component.actorMotionCompClient mod.client.component.actorRenderCompClient
mod.client.component.attrCompClient mod.client.component.audioCustomCompClient
mod.client.component.auxValueCompClient mod.client.component.biomeCompClient
mod.client.component.blockCompClient mod.client.component.blockGeometryCompClient
mod.client.component.blockInfoCompClient mod.client.component.blockUseEventWhiteListCompClient
mod.client.component.brightnessCompClient mod.client.component.cameraCompClient
mod.client.component.chunkSourceCompClient mod.client.component.collisionBoxCompClient
mod.client.component.configCompClient mod.client.component.deviceCompClient
mod.client.component.effectCompClient mod.client.component.engineCompFactoryClient
mod.client.component.engineEffectBindControlComp mod.client.component.engineTypeCompClient
mod.client.component.fogCompClient mod.client.component.frameAniControlComp
mod.client.component.frameAniEntityBindComp mod.client.component.frameAniSkeletonBindComp
mod.client.component.frameAniTransComp mod.client.component.gameCompClient
mod.client.component.healthCompClient mod.client.component.itemCompClient
mod.client.component.modAttrCompClient mod.client.component.modelCompClient
mod.client.component.nameCompClient mod.client.component.neteaseShopCompClient
mod.client.component.operationCompClient mod.client.component.particleControlComp
mod.client.component.particleEntityBindComp mod.client.component.particleSkeletonBindComp
mod.client.component.particleSystemCompClient mod.client.component.particleTransComp
mod.client.component.playerAnimCompClient mod.client.component.playerCompClient
mod.client.component.playerViewCompClient mod.client.component.posCompClient
mod.client.component.postProcessControlComp mod.client.component.queryVariableCompClient
mod.client.component.recipeCompClient mod.client.component.rideCompClient
mod.client.component.rotCompClient mod.client.component.skyRenderCompClient
mod.client.component.tameCompClient mod.client.component.textBoardCompClient
mod.client.component.textNotifyCompClient mod.client.component.timeCompClient
mod.client.component.virtualWorldCompClient mod.client.extraClientApi mod.client.system
mod.client.system.clientSystem mod.client.ui mod.client.ui.CustomUIControlProxy
mod.client.ui.CustomUIScreenProxy mod.client.ui.NativeScreenManager mod.client.ui.controls
mod.client.ui.controls.baseUIControl mod.client.ui.controls.buttonUIControl
mod.client.ui.controls.gridUIControl mod.client.ui.controls.imageUIControl
mod.client.ui.controls.inputPanelUIControl mod.client.ui.controls.itemRendererUIControl
mod.client.ui.controls.labelUIControl mod.client.ui.controls.minimapUIControl
mod.client.ui.controls.neteaseComboBoxUIControl mod.client.ui.controls.neteasePaperDollUIControl
mod.client.ui.controls.progressBarUIControl mod.client.ui.controls.scrollViewUIControl
mod.client.ui.controls.selectionWheelUIControl mod.client.ui.controls.sliderUIControl
mod.client.ui.controls.stackPanelUIControl mod.client.ui.controls.switchToggleUIControl
mod.client.ui.controls.textEditBoxUIControl mod.client.ui.miniMapBaseScreen
mod.client.ui.screenController mod.client.ui.screenNode mod.client.ui.viewBinder
mod.client.ui.viewRequest mod.common mod.common.BiomeType mod.common.BlockType mod.common.EffectType
mod.common.EnchantType mod.common.EntityType mod.common.ItemType mod.common.KeyBoardType
mod.common.SysSoundType mod.common.component mod.common.component.baseComponent
mod.common.component.blockPaletteComp mod.common.entity mod.common.entity.entityconst
mod.common.minecraftEnum mod.common.mod mod.common.system mod.common.system.baseSystem
mod.common.utils mod.common.utils.colorUtil mod.common.utils.mcmath mod.common.utils.timer mod.server
mod.server.blockEntityData mod.server.component mod.server.component.achievementCompServer
mod.server.component.actionCompServer mod.server.component.actorCollidableCompServer
mod.server.component.actorLootCompServer mod.server.component.actorMotionCompServer
mod.server.component.actorOwnerCompServer mod.server.component.actorPushableCompServer
mod.server.component.aiCommandCompServer mod.server.component.attrCompServer
mod.server.component.auxValueCompServer mod.server.component.biomeCompServer
mod.server.component.blockCompServer mod.server.component.blockEntityExDataCompServer
mod.server.component.blockInfoCompServer mod.server.component.blockStateCompServer
mod.server.component.blockUseEventWhiteListCompServer mod.server.component.breathCompServer
mod.server.component.bulletAttributesCompServer mod.server.component.chatExtensionCompServer
mod.server.component.chestContainerCompServer mod.server.component.chunkSourceComp
mod.server.component.collisionBoxCompServer mod.server.component.commandCompServer
mod.server.component.controlAiCompServer mod.server.component.dimensionCompServer
mod.server.component.effectCompServer mod.server.component.engineCompFactoryServer
mod.server.component.engineTypeCompServer mod.server.component.entityComponentServer
mod.server.component.entityDefinitionsCompServer mod.server.component.entityEventCompServer
mod.server.component.exDataCompServer mod.server.component.expCompServer
mod.server.component.explosionCompServer mod.server.component.featureCompServer
mod.server.component.flyCompServer mod.server.component.gameCompServer
mod.server.component.gravityCompServer mod.server.component.httpToWebServerCompServer
mod.server.component.hurtCompServer mod.server.component.interactCompServer
mod.server.component.itemBannedCompServer mod.server.component.itemCompServer
mod.server.component.levelCompServer mod.server.component.lootCompServer
mod.server.component.mobSpawnCompServer mod.server.component.modAttrCompServer
mod.server.component.modelCompServer mod.server.component.moveToCompServer
mod.server.component.msgCompServer mod.server.component.nameCompServer
mod.server.component.persistenceCompServer mod.server.component.petCompServer
mod.server.component.playerCompServer mod.server.component.portalCompServer
mod.server.component.posCompServer mod.server.component.projectileCompServer
mod.server.component.recipeCompServer mod.server.component.redStoneCompServer
mod.server.component.rideCompServer mod.server.component.rotCompServer
mod.server.component.scaleCompServer mod.server.component.shareableCompServer
mod.server.component.tagCompServer mod.server.component.tameCompServer
mod.server.component.timeCompServer mod.server.component.weatherCompServer mod.server.extraServerApi
mod.server.gamePlay mod.server.gamePlay.AI mod.server.gamePlay.AI.customGoal mod.server.serverEvent
mod.server.system mod.server.system.serverSystem mod_log posixpath random re server
server.blockEntityData server.component server.component.achievementCompServer
server.component.actionCompServer server.component.actorCollidableCompServer
server.component.actorLootCompServer server.component.actorMotionCompServer
server.component.actorOwnerCompServer server.component.actorPushableCompServer
server.component.aiCommandCompServer server.component.attrCompServer
server.component.auxValueCompServer server.component.biomeCompServer server.component.blockCompServer
server.component.blockEntityExDataCompServer server.component.blockInfoCompServer
server.component.blockStateCompServer server.component.blockUseEventWhiteListCompServer
server.component.breathCompServer server.component.bulletAttributesCompServer
server.component.chatExtensionCompServer server.component.chestContainerCompServer
server.component.chunkSourceComp server.component.collisionBoxCompServer
server.component.commandCompServer server.component.controlAiCompServer
server.component.dimensionCompServer server.component.effectCompServer
server.component.engineCompFactoryServer server.component.engineTypeCompServer
server.component.entityComponentServer server.component.entityDefinitionsCompServer
server.component.entityEventCompServer server.component.exDataCompServer
server.component.expCompServer server.component.explosionCompServer server.component.featureCompServer
server.component.flyCompServer server.component.gameCompServer server.component.gravityCompServer
server.component.httpToWebServerCompServer server.component.hurtCompServer
server.component.interactCompServer server.component.itemBannedCompServer
server.component.itemCompServer server.component.levelCompServer server.component.lootCompServer
server.component.mobSpawnCompServer server.component.modAttrCompServer
server.component.modelCompServer server.component.moveToCompServer server.component.msgCompServer
server.component.nameCompServer server.component.persistenceCompServer server.component.petCompServer
server.component.playerCompServer server.component.portalCompServer server.component.posCompServer
server.component.projectileCompServer server.component.recipeCompServer
server.component.redStoneCompServer server.component.rideCompServer server.component.rotCompServer
server.component.scaleCompServer server.component.shareableCompServer server.component.tagCompServer
server.component.tameCompServer server.component.timeCompServer server.component.weatherCompServer
server.extraServerApi server.gamePlay server.gamePlay.AI server.gamePlay.AI.customGoal
server.serverEvent server.system server.system.serverSystem singleton string struct threading time
traceback types uuid warnings weakref zlib
""".split())
